"""Coordinate the automatic pick cycle on the FastAPI event loop."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import deque
from collections.abc import Callable

import cv2
import numpy as np

from backend.app.ai.decoder import parse_parcel_payload
from test_server.auto_learning import AutoTrial
from test_server.box_line import BoxLine, DifficultAngleError
from test_server.visual_gate import SETTLE, VisualCheck
from test_server.belt_detection import BeltVision
from test_server.detail_qr import detail_codes, preview_codes
from test_server.taught_line import AUTO_BELT_SPEED_PCT, TaughtLine
from test_server.pick_samples import SamplePickVision
from test_server.picking import PickVision, decode_jpeg, stable_target


logger = logging.getLogger(__name__)
SETTLE_SECONDS = 0.65
LOCATE_TIMEOUT_SECONDS = 5
QR_RETRY_MESSAGE = "Chưa đọc được QR sau khi dừng. Đang thử lại."
PICK_TIMEOUT_SECONDS = 55  # Ten steps at up to 2.7 s of interpolation + 2 s pause each.
CAMERA_MAX_AGE = 0.8
TRIAL_TIMEOUT_SECONDS = 10
MAX_CONSECUTIVE_MISSES = 3

VISION_ERRORS = {
    "size_changed": "Độ phân giải camera đã đổi. Cần hiệu chuẩn lại.",
    "empty": "Không thấy vật trong vùng gắp.",
    "multiple": "Thấy nhiều vật trong vùng gắp.",
    "edge": "Vật chạm mép vùng gắp.",
    "partial": "Vật đang ở mép ảnh. Chờ thấy trọn vật.",
    "no_top": "Không xác định được một mặt nắp sáng.",
    "scene_changed": "Ảnh đã thay đổi nhiều. Kiểm tra camera và ảnh nền trống.",
}


def read_zone(image, contour, detail, channels_only=False) -> tuple[str, str] | None:
    """One exposure, one identity. Never treat variants of one image as votes."""
    x, y, w, h = cv2.boundingRect(contour)
    left, top = max(x - 18, 0), max(y - 18, 0)
    right, bottom = min(x + w + 18, image.shape[1]), min(y + h + 18, image.shape[0])
    codes = detail_codes(detail, image.shape[1::-1], (left, top, right, bottom)) if detail else []
    if not codes:
        codes = preview_codes(image[top:bottom, left:right], channels_only=channels_only)
        for code in codes:
            if code.bbox:
                code.bbox = [(px + left, py + top) for px, py in code.bbox]
    matches = set()
    for code in codes:
        if not code.bbox or not code.raw_payload:
            continue
        center = tuple(sum(pt[i] for pt in code.bbox) / len(code.bbox) for i in (0, 1))
        if cv2.pointPolygonTest(contour, center, False) >= 0:
            matches.add((code.zone, code.raw_payload))
    if len(matches) > 1:
        raise ValueError("Nhiều mã khác nhau trên cùng kiện. Dừng để kiểm tra tem.")
    if not matches:
        return None
    match = matches.pop()
    return match if match[0] in ("BAC", "TRUNG", "NAM") else None


class PickController:
    def __init__(self, send, connected, camera_uid, frame, *, report=None):
        self.report = report
        self.send: Callable[[str], bool] = send
        self.connected = connected
        self.camera_uid = camera_uid
        self.frame = frame
        self.completed = 0
        self.event_sink = None
        self.event_id = None
        self.learning: AutoTrial | None = None
        self.learning_task: asyncio.Task | None = None
        self.history = deque(maxlen=40)
        self.learned = 0
        self.state = "idle"
        self.message = "Đang chờ bật chế độ tự động."
        self.target = None
        self.vision: PickVision | SamplePickVision | TaughtLine | BoxLine | None = None
        self.heartbeat: asyncio.Task | None = None
        self.worker: asyncio.Task | None = None
        self.watcher: asyncio.Task | None = None
        self.camera_trial = False
        self.use_ir = False
        self.guided = False
        self.ir_trial = False
        self.review_pause = False
        self.auto_retry_miss = False
        self.consecutive_misses = 0
        self.pending_review: dict | None = None
        self._pending_trial: AutoTrial | None = None
        self._expect_pause_stop = False
        self.held_at = 0.
        self.qr_ms = None
        self.trial_stop_reason: str | None = None
        self.deadline = 0.0

    @property
    def active(self) -> bool:
        return self.vision is not None or self.camera_trial

    def status(self) -> dict:
        return {
            "state": self.state, "message": self.message, "target": self.target,
            "active": self.active, "pending_review": self.pending_review, "guided": self.guided,
            "consecutive_misses": self.consecutive_misses,
        }

    def start(self, vision: PickVision | SamplePickVision | TaughtLine | BoxLine, *, use_ir=False,
              review_pause=False, auto_retry_miss=False, guided=False, ir_trial=False) -> None:
        if self.active:
            raise ValueError("Chế độ tự động đang chạy.")
        if guided and (not isinstance(vision, TaughtLine) or not vision.store or not review_pause):
            raise ValueError("Kiểm tra trước kẹp cần bộ mẫu và chế độ chờ đánh giá.")
        if ir_trial and (not use_ir or guided):
            raise ValueError("Chạy thử IR chỉ được cấp vật và dừng.")
        self.ir_trial = ir_trial
        self.guided = guided
        self.completed = self.learned = self.consecutive_misses = 0
        self.vision = vision
        self.use_ir = use_ir or isinstance(vision, TaughtLine)
        self.review_pause = bool(review_pause and isinstance(vision, TaughtLine) and vision.store is not None)
        self.auto_retry_miss = bool(auto_retry_miss and not guided and isinstance(vision, TaughtLine))
        self.pending_review = None
        self._pending_trial = None
        self._expect_pause_stop = False
        self.qr_ms = None
        self.target = None
        self.state, self.message = "arming", "Đang kiểm tra điểm trung chuyển với ESP32."
        self.deadline = time.monotonic() + 3
        transit = ",".join(map(str, vision.setup.poses["transit"]))
        if self.use_ir and not self.send(f"BELT:SPEED:{AUTO_BELT_SPEED_PCT}"):
            self.stop("Không đặt được tốc độ cấp vật.")
            raise ValueError(self.message)
        arm_command = "SORT:IR" if self.use_ir else "SORT:ARM"
        if not self.send(f"{arm_command}:{transit}"):
            self.stop("Không gửi được lệnh bật chế độ tự động.")
            raise ValueError(self.message)
        self.heartbeat = asyncio.create_task(self.keep_alive())

    def training_status(self):
        return dict(learned=self.learned, candidate=self.learning.status() if self.learning else None,
                    history=list(self.history), state=self.state,
                    pending_review=self.pending_review, consecutive_misses=self.consecutive_misses)

    def _record_result(self, saved, text, center=None, outcome="interrupted"):
        self.history.appendleft(dict(at=time.time(), saved=saved, outcome=outcome,
                                     message=text, center=center))
        if self.report:
            self.report(text)

    def _resume_ir_cycle(self, message: str) -> bool:
        if not isinstance(self.vision, (TaughtLine, BoxLine)) or not self.use_ir:
            return False
        if not self.connected() or self.camera_uid() != self.vision.setup.camera_uid:
            self.stop("Mất kết nối ESP32 hoặc camera đã đổi.")
            return False
        try:
            current = asyncio.current_task()
        except RuntimeError:
            current = None
        for task in (self.worker, self.watcher):
            if task is not None and task is not current:
                task.cancel()
        self.worker = self.watcher = None
        self._expect_pause_stop = False
        self.pending_review = None
        self._pending_trial = None
        self.target = None
        if isinstance(self.vision, BoxLine):
            if self.vision.advice_task is not None:
                if not self.vision.advice_task.done():
                    self.vision.advice_task.cancel()
                self.vision.advice_task = None
            self.vision.last_lift_qr = None
        self.state, self.message = "arming", message
        self.deadline = time.monotonic() + 3
        transit = ",".join(map(str, self.vision.setup.poses["transit"]))
        if not self.send(f"BELT:SPEED:{AUTO_BELT_SPEED_PCT}"):
            self.stop("Không đặt được tốc độ cấp vật khi tiếp tục Auto.")
            return False
        if not self.send(f"SORT:IR:{transit}"):
            self.stop("Không gửi được lệnh tiếp tục Auto đến ESP32.")
            return False
        if self.heartbeat is None or self.heartbeat.done():
            try:
                asyncio.get_running_loop()
                self.heartbeat = asyncio.create_task(self.keep_alive())
            except RuntimeError:
                self.heartbeat = None
        return True

    def _pause_for_review(self, trial: AutoTrial) -> None:
        photos, photo_stage = trial.photos()
        self._pending_trial = trial
        self.pending_review = dict(
            attempt_id=trial.key,
            center=list(trial.center),
            measured_center=trial.measured_center,
            pose=list(trial.prediction["pose"]),
            above_pose=list(trial.prediction["above_pose"]),
            base_pose=trial.prediction.get("base_pose"),
            adjustment=trial.prediction.get("adjustment"),
            method=trial.prediction.get("method"),
            zone=trial.zone,
            duplicate=trial.duplicate,
            at=trial.stamp,
            finished_at=time.time(),
            photo_stage=photo_stage,
            has_photo="confirm" in photos,
            photos=sorted(photos.keys()),
            visual_checks=trial.visual.trace if trial.visual else [],
        )
        try:
            current = asyncio.current_task()
        except RuntimeError:
            current = None
        if self.heartbeat is not None and self.heartbeat is not current:
            self.heartbeat.cancel()
        self.heartbeat = None
        self._expect_pause_stop = True
        self.state = "awaiting_review"
        self.deadline = 0
        self.message = f"Gắp thành công ({trial.zone})! Đánh giá Tốt hoặc Chưa tốt để chạy tiếp."
        # Immediately halt the belt that SORT:DONE started; arm stays safely at HOME.
        self.send("STOP")

    def submit_review_and_continue(self, rating: str, *, delta=None, note: str = "") -> dict:
        if self.state != "awaiting_review" or self.pending_review is None or not isinstance(self.vision, TaughtLine):
            raise ValueError("Hiện không có lượt gắp nào đang chờ đánh giá.")
        if rating not in ("good", "needs_tune", "bad"):
            raise ValueError("Chọn đánh giá Tốt (good), Chưa tốt (needs_tune) hoặc Không đạt (bad).")
        review_info = self.pending_review
        trial = self._pending_trial
        vision = self.vision
        saved = vision.history.set_review(review_info["attempt_id"], rating, delta=delta, note=note)
        promoted = None
        if rating == "good" and trial is not None:
            if not trial.duplicate:
                try:
                    self.vision = trial.save_point()
                    vision = self.vision
                    self.learned += 1
                    promoted = {"action": "created", "center_px": list(trial.center)}
                except Exception:
                    logger.exception("Could not save approved Auto point")
            elif trial.prediction.get("method") in ("review_tuned", "miss_tuned", "rl_policy"):
                try:
                    store = vision.store
                    ref = vision.ref
                    size = vision.setup.frame_size
                    pose, lift = trial.prediction["pose"], trial.prediction["above_pose"]
                    jpeg = vision.history.photo(trial.key, "before") or vision.history.photo(trial.key, "confirm")
                    promoted = store.promote_pose(
                        trial.key, ref["camera"], size, ref["group_name"],
                        trial.center[0], trial.center[1], pose, lift, jpeg,
                        open_angle=TaughtLine.WAYPOINT[5], note=note,
                    )
                    self.vision = TaughtLine(
                        vision.setup.camera_uid, ref,
                        store.mapping(vision.setup.camera_uid, size, ref["group_name"]).points,
                        store=store,
                    )
                    vision = self.vision
                    self.learned += 1
                except Exception:
                    logger.exception("Could not promote tuned approved pose; keeping review override")
        vision.refresh_history()
        next_prediction = None
        try:
            next_prediction = vision.check_position({"center_px": review_info["center"]})
        except ValueError:
            next_prediction = None
        if self.report:
            if rating == "good":
                self.report(f"Đánh giá TỐT tại {tuple(review_info['center'])} · Đã lưu chuẩn & tiếp tục Auto.")
            elif rating == "needs_tune":
                self.report(f"Đánh giá CHƯA TỐT tại {tuple(review_info['center'])} · Bộ não tự hiệu chỉnh ±1–2° cho lần sau & tiếp tục Auto.")
            else:
                self.report(f"Đánh giá KHÔNG ĐẠT tại {tuple(review_info['center'])} · Đã loại bỏ góc cũ & tiếp tục Auto.")
        self.consecutive_misses = 0
        resumed = self._resume_ir_cycle("Đã ghi nhận đánh giá. Đang tiếp tục chạy Auto…")
        return {
            "ok": True,
            **saved,
            "promoted": promoted,
            "next_prediction": next_prediction,
            "resumed": resumed,
        }

    def _begin_pick(self, reading, zone, stamp, *, box=False, center=None):
        if self.event_sink:
            code = parse_parcel_payload(reading[1]).tracking_code if reading else None
            self.event_id = self.learning.key if self.learning else uuid.uuid4().hex
            if box:
                self.event_sink("begin_box", self.event_id, code, zone or "PENDING", stamp, center)
            else:
                self.event_sink("begin_pick", self.event_id, code, zone, stamp)

    def _resolve_pick(self, reading, zone):
        if self.event_id and self.event_sink:
            parcel = parse_parcel_payload(reading[1] if reading else None)
            self.event_sink("resolve_pick", self.event_id, parcel.tracking_code, zone, time.time(),
                            parcel.shipment_details())

    def _finish_pick(self, outcome):
        if self.event_id and self.event_sink:
            self.event_sink("end_pick", self.event_id, outcome, time.time())
        self.event_id = None

    def _end_learning(self, cancelled=None, *, ir_blocked=False):
        trial, self.learning = self.learning, None
        if self.learning_task:
            self.learning_task.cancel()
            self.learning_task = None
        if trial is None:
            self._finish_pick("interrupted" if cancelled else "success")
            return "none", None
        saved, feedback = False, 0
        linked = self.connected() and self.camera_uid() == trial.vision.setup.camera_uid
        if cancelled and not ir_blocked:
            outcome, text = "interrupted", cancelled
        elif not linked:
            outcome, text = "unverified", "Mất kết nối hoặc camera đã đổi."
        elif trial.missed():
            outcome, feedback = "failed", -1
            text = ("Kẹp đẩy lệch trụ, vật vẫn còn trên băng." if trial.evidence.displaced >= 3
                    else "Camera vẫn thấy trụ tại chỗ sau lần gắp.")
        elif ir_blocked:
            outcome, text, feedback = "failed", cancelled or "IR vẫn bị chắn sau khi thả.", -1
        else:
            try:
                trial.verify()
            except ValueError as exc:
                outcome, text = "unverified", str(exc)
            else:
                outcome, feedback = "success", 1
                text = "Đã xác nhận nâng vật và mở kẹp."
        try:
            trial.vision.history.record(trial, outcome, text, feedback)
            if outcome == "success" and not trial.duplicate and not self.review_pause:
                self.vision = trial.save_point()
                self.learned += 1
                saved = True
                text += " Đã thêm điểm mới."
            elif hasattr(trial.vision, "refresh_history"):
                trial.vision.refresh_history()
            elif feedback:
                vision = trial.vision
                vision.scores = vision.history.scores(vision.ref["camera"], vision.ref["group_name"])
        except Exception:
            logger.exception("Could not persist Auto result")
            text += " Lỗi ghi nhật ký hoặc cập nhật mẫu."
        self._finish_pick(outcome)
        self._record_result(saved, text, trial.center, outcome)
        return outcome, trial

    async def _check_open(self, trial, jpeg, stamp):
        gate = trial.visual
        if time.monotonic() >= gate.deadline:
            raise ValueError(gate.problem + " Đã dừng, chưa đóng kẹp.")
        if not gate.pose_at or stamp <= gate.opened + SETTLE or stamp <= trial.last_frame:
            return
        trial.last_frame = stamp
        if not 0 <= time.time() - stamp <= .15:
            gate.frames.clear()
            return
        try:
            measured = await asyncio.to_thread(gate.measure, trial, jpeg)
            if self.learning is not trial or self.state != "picking" or gate.phase != "checking":
                return
            decision = gate.evaluate(trial, measured, stamp)
        except ValueError as exc:
            gate.problem = str(exc)
            gate.frames.clear()
            return
        trial.preclose = (stamp, jpeg)
        if not decision:
            return
        if (not self.connected() or self.camera_uid() != trial.vision.setup.camera_uid
                or not 0 <= time.time() - stamp <= .2 or not 0 <= time.time() - gate.pose_at <= .25
                or time.monotonic() >= gate.deadline or trial.ir_clear):
            raise ValueError("Không còn đủ tín hiệu để xác nhận đóng kẹp.")
        action, reason = decision
        command = f"SORT:DECIDE:{gate.token}:{gate.round}:{action}"
        if not self.send(command):
            raise ValueError("Mất liên lạc trước khi đóng kẹp.")
        gate.commit(trial, action)
        self.message = reason
        if self.report:
            self.report(reason)

    async def _watch_learning(self, trial):
        try:
            if not trial.visual:
                await asyncio.to_thread(trial.prepare)
            next_pose = 0.
            while self.learning is trial and self.state == "picking":
                jpeg, stamp = self.frame()[:2]
                if (not self.connected() or self.camera_uid() != trial.vision.setup.camera_uid
                        or not jpeg or not 0 <= time.time()-stamp <= CAMERA_MAX_AGE
                        or stamp-trial.last_frame > CAMERA_MAX_AGE):
                    raise ValueError("Mất tín hiệu trong lúc kiểm tra.")
                if trial.confirmed < 3 and time.monotonic() >= next_pose:
                    if not self.send("SORT:POSE"):
                        raise ValueError("Không đọc được góc ESP32.")
                    next_pose = time.monotonic() + (.025 if not trial.confirmed and not trial.visual else .075)
                if trial.visual and trial.visual.phase == "checking":
                    await self._check_open(trial, jpeg, stamp)
                elif stamp > trial.last_frame:
                    if trial.confirmed:
                        await asyncio.to_thread(trial.observe, jpeg, stamp, trial.confirmed)
                    else:
                        trial.last_frame = stamp
                # Near the top of the frame the rising cylinder is visible
                # only briefly. Sample more frames without flooding UART.
                await asyncio.sleep(.012 if not trial.confirmed else .018 if trial.confirmed < 3 else .075)
        except ValueError as exc:
            trial.failure = str(exc)
        except Exception:
            trial.failure = "Không xác minh được lần gắp."
            logger.exception("Automatic pick verification failed")
        if trial.visual and trial.failure and self.learning is trial:
            self.stop(trial.failure)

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

    def stop(self, fault: str | None = None, *, send_stop: bool = True, ir_blocked=False) -> bool:
        # Hardware stop must never wait on a database transaction.
        sent = self.send("STOP") if send_stop else True
        if self.learning is not None:
            self._end_learning(fault or "Chu trình bị dừng.", ir_blocked=ir_blocked)
        elif self.event_id:
            self._finish_pick("interrupted")
        elif self.state == "locating" and isinstance(self.vision, TaughtLine):
            self._record_result(False, fault or "Đã dừng trước khi gắp.")
        if isinstance(self.vision, BoxLine) and self.vision.advice_task is not None:
            self.vision.advice_task.cancel()
        self.vision = None
        self.use_ir = False
        self.guided = False
        self.ir_trial = False
        self.review_pause = False
        self.auto_retry_miss = False
        self.consecutive_misses = 0
        self.pending_review = None
        self._pending_trial = None
        self._expect_pause_stop = False
        self.camera_trial = False
        self.trial_stop_reason = None
        self.deadline = 0
        current = asyncio.current_task()
        for task in (self.heartbeat, self.worker, self.watcher):
            if task is not None and task is not current:
                task.cancel()
        self.heartbeat = self.worker = self.watcher = None
        if fault and self.report:
            self.report(fault)
        self.state = "fault" if fault else "idle"
        self.message = fault or "Đã yêu cầu dừng cánh tay và băng chuyền."
        return sent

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
            never_stop_box = isinstance(self.vision, BoxLine) and getattr(self.vision, "continuous", True)
            if not self.connected() or not self.send("SORT:PING"):
                self.stop("Mất liên lạc với ESP32.")
            elif never_stop_box:
                # Continuous BoxLine Auto only stops on manual Stop / E-stop or ESP32 disconnect.
                if self.state == "box_hold" and self.deadline and time.monotonic() >= self.deadline:
                    self.deadline = time.monotonic() + 2
                    self.send("STOP")
                continue
            elif (self.use_ir or self.state in {"picking", "arming"}) and self.vision and (self.camera_uid() != self.vision.setup.camera_uid or
                                time.time() - self.frame()[1] > CAMERA_MAX_AGE):
                self.stop("Camera gắp mất ảnh hoặc đã thay đổi.")
            elif self.deadline and time.monotonic() >= self.deadline:
                self.stop("Hết 10 giây chưa thấy vật qua IR. Đã yêu cầu dừng." if self.state == "waiting" and (self.ir_trial or isinstance(self.vision, BoxLine))
                          else "ESP32 chưa xác nhận chu trình. Đã yêu cầu dừng.")

    def on_serial(self, line: str) -> None:
        if not self.active:
            return
        if self.learning is not None:
            if self.learning.visual:
                try:
                    self.learning.visual.report(self.learning, line)
                except ValueError as exc:
                    self.stop(str(exc))
                    return
                if line.startswith("SORT:OPEN:"):
                    self.message = "Kẹp đang mở. Đo hai chốt và thân trụ trên ba ảnh mới."
            elif line.startswith("SORT:POSE:") and self.camera_uid() == self.learning.vision.setup.camera_uid:
                self.learning.capture_preclose(line, self.frame)
            self.learning.serial(line)
        if self.camera_trial:
            if self.state == "trial_stopping" and line.startswith("BELT_STATUS:") and ",state=STOPPED" in line:
                reason = self.trial_stop_reason
                self.stop(send_stop=False)
                self.state, self.message = "holding", f"{reason} ESP32 xác nhận băng chuyền đã dừng."
                return
        if self.state == "box_hold" and line == "LOG:EMERGENCY_STOP":
            # The IR controller has released the belt and acknowledged our STOP.
            self.state = "locating"
            self.message = "IR đã dừng băng. Đang đối chiếu hộp và QR."
            self.deadline = 0 if getattr(self.vision, "continuous", True) else time.monotonic() + 12
            self.worker = asyncio.create_task(self.locate_and_pick(self.vision))
            return
        if line == "DETECT" and self.state in {"trial", "waiting"}:
            # Older firmware can stop its motor locally on IR before the web acts.
            self.stop("ESP32 đã gửi DETECT trước khi Camera 1 yêu cầu dừng. Kiểm tra phiên bản firmware.",
                      send_stop=False)
            return
        if line == "LOG:EMERGENCY_STOP" and self.state == "awaiting_review" and self._expect_pause_stop:
            self._expect_pause_stop = False
            return
        if line == "ERROR:IR_NOT_CLEAR" and self.state == "picking" and self.auto_retry_miss and isinstance(self.vision, TaughtLine):
            self._end_learning("IR vẫn bị chắn sau khi thả.", ir_blocked=True)
            self.worker = None
            self.consecutive_misses += 1
            if self.consecutive_misses >= MAX_CONSECUTIVE_MISSES:
                self.stop(
                    f"Gắp hụt {MAX_CONSECUTIVE_MISSES} lần liên tiếp (IR vẫn bị chắn). Đã dừng để kiểm tra vật và kẹp.",
                    send_stop=False,
                )
                return
            if self.report:
                self.report(
                    f"Gắp hụt ({self.consecutive_misses}/{MAX_CONSECUTIVE_MISSES}) · Đã đánh dấu nội suy sai · Tay về HOME, định vị lại vị trí mới."
                )
            self._resume_ir_cycle(
                f"Gắp hụt lần {self.consecutive_misses}/{MAX_CONSECUTIVE_MISSES} — tay đã về HOME, đang đọc lại vị trí mới…"
            )
            return
        if line.startswith("ERROR:"):
            if (isinstance(self.vision, BoxLine) and getattr(self.vision, "continuous", True)
                    and line not in {"ERROR:BELT_STALL", "ERROR:SORT_LINK_LOST", "ERROR:UNKNOWN_CMD:SORT:IR"}):
                if self.report:
                    self.report(f"ESP32 báo {line} · không tự dừng Auto, tự khởi động lại chu trình IR.")
                self._resume_ir_cycle(f"Bỏ qua {line} · đang tiếp tục chạy Auto…")
                return
            reasons = {
                "ERROR:VISION_TIMEOUT": "ESP32 đã dừng vì quá hạn chờ kiểm tra kẹp.",
                "ERROR:VISION_SEQUENCE": "Chuỗi hạ kẹp không hợp lệ. Đã dừng.",
                "ERROR:VISION_DECISION": "ESP32 từ chối lệnh kiểm tra kẹp. Kiểm tra IR và lượt gắp.",
                "ERROR:VISION_REJECTED": "Độ lệch ngoài giới hạn. Đã rút tay về HOME, chưa đóng kẹp.",
                "ERROR:IR_NOT_CLEAR": "IR vẫn bị chắn sau khi thả. Đã dừng băng.",
                "ERROR:UNKNOWN_CMD:SORT:IR": "ESP32 chưa hỗ trợ dừng theo IR.",
                "ERROR:BELT_STALL": "Băng chuyền báo tốc độ gần 0 khi đang cấp lực. Kiểm tra băng chuyền và encoder.",
                "ERROR:SORT_TRANSIT": "Cánh tay cần ở đúng tư thế trung chuyển đã lưu.",
                "ERROR:SORT_BUSY": "ESP32 đang xử lý lệnh khác. Dừng hệ thống trước khi bật tự động.",
                "ERROR:DETECT_TIMEOUT": "ESP32 đã hết thời gian chờ định vị.",
                "ERROR:SORT_LINK_LOST": "ESP32 đã dừng vì mất liên lạc.",
                "ERROR:SORT_NO_HELD_OBJECT": "Cảm biến không còn thấy vật tại điểm dừng.",
            }
            self.stop(reasons.get(line, f"ESP32 báo lỗi ({line})."), ir_blocked=line=="ERROR:IR_NOT_CLEAR")
        elif line in {"READY", "LOG:EMERGENCY_STOP"}:
            self.stop("ESP32 đã khởi động lại hoặc nhận lệnh dừng.", send_stop=line == "READY")
        elif line == "SORT:READY" and self.state == "arming":
            self.state = "waiting"
            single_box = isinstance(self.vision, BoxLine) and not getattr(self.vision, "continuous", True)
            self.deadline = time.monotonic() + 10 if self.ir_trial or single_box else 0
            if self.use_ir:
                self.message = f"Băng đang chạy ở mức {AUTO_BELT_SPEED_PCT}%. Chờ cảm biến IR."
            else:
                self.message = "Băng đang chạy. Chờ vật vào vùng gắp."
                self.watcher = asyncio.create_task(self.watch_camera())
        elif ((self.use_ir and line == "SORT:HELD_IR" and self.state == "waiting")
              or (not self.use_ir and line == "SORT:HELD_CAMERA" and self.state == "requesting_hold")):
            if self.ir_trial:
                if self.stop():
                    self.state, self.message = "holding", "IR đã dừng băng. Chưa gửi lệnh gắp."
                else:
                    self.state, self.message = "fault", "Mất kết nối khi dừng thử IR."
                return
            self.held_at, self.qr_ms = time.monotonic(), None
            if isinstance(self.vision, BoxLine):
                if getattr(self.vision, "on_cycle_start", None):
                    self.vision.on_cycle_start()
                self.state, self.deadline = "box_hold", time.monotonic() + 2
                self.message = "Chờ ESP32 xác nhận đã ngắt cấp băng."
                if not self.send("STOP"):
                    self.stop("Không xác nhận được dừng băng.")
                return
            if self.watcher is not None:
                self.watcher.cancel()
            self.state, self.message = "locating", "Băng chuyền đã dừng. Đang định vị vật."
            if self.use_ir:
                self.message = "IR đã dừng băng. Đang đọc QR và kiểm tra vị trí."
            self.deadline = time.monotonic() + 12
            self.worker = asyncio.create_task(self.locate_and_pick(self.vision))
        elif line == "SORT:DONE" and self.state == "picking" and not isinstance(self.vision, BoxLine):
            outcome, trial = self._end_learning()
            self.worker = None
            if trial is None:
                self.completed += 1
            elif outcome == "success":
                self.completed += 1
                self.consecutive_misses = 0
                if self.review_pause and isinstance(self.vision, TaughtLine):
                    self._pause_for_review(trial)
                    return
            elif self.guided:
                self.stop("Chưa xác nhận nâng trụ. Đã giữ băng dừng để kiểm tra.")
                return
            elif self.auto_retry_miss:
                self.consecutive_misses += 1
                if self.consecutive_misses >= MAX_CONSECUTIVE_MISSES:
                    self.stop(
                        f"Gắp không thành công {MAX_CONSECUTIVE_MISSES} lần liên tiếp. Đã dừng để kiểm tra vật và kẹp."
                    )
                    return
                if self.report:
                    reason = "Chưa xác minh được lần gắp" if outcome == "unverified" else "Gắp chưa thành công"
                    self.report(f"{reason} ({self.consecutive_misses}/{MAX_CONSECUTIVE_MISSES}). Chờ vị trí mới.")
            if self.use_ir:
                self.state, self.message = "waiting", "Đã chạy hết chu trình. Chờ IR phát hiện kiện tiếp theo."
                self.deadline = 0
                return
            self.state, self.message = "waiting", "Đã chạy hết chuỗi gắp thả. Đang chờ vật tiếp theo."
            self.deadline = 0
            self.watcher = asyncio.create_task(self.watch_camera())

    async def watch_camera(self, *, trial_vision: BeltVision | None = None):
        trial = trial_vision is not None
        expected_state = self.state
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
                jpeg, timestamp = self.frame()[:2]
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
                status = found["status"]
                if status in {"size_changed", "scene_changed", "model_unavailable", "multiple"}:
                    self.stop(found.get("message") or VISION_ERRORS.get(status, "Không nhận diện được vùng gắp."))
                    return
                seen = seen + 1 if status == "located" else 0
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

    async def _execute_box(self, vision: BoxLine, found, image, plan, center, zone, *, belt_reading=None):
        if plan["method"] == "segment":
            vision.diagnose("position", found)
        if plan.get("difficult_angle_diag") and getattr(vision, "on_difficult_angle", None):
            diag = plan["difficult_angle_diag"]
            vision.on_difficult_angle(vision, DifficultAngleError(diag["message"], diag), found)
        self.target = dict(center_px=center, zone=zone, method=plan["method"], lift_qr=vision.lift_qr)
        self.state, self.deadline = "picking", time.monotonic() + 90
        vision.lifted_reading = None
        raw_center = found.get("grasp_center_px")
        if raw_center is None and found.get("raw") is not None:
            raw_center = np.asarray(found["raw"]).reshape(-1, 2).mean(axis=0).tolist()
        self._begin_pick(belt_reading, zone, time.time(), box=True,
                         center=None if found.get("belt_only_fallback") else raw_center)
        attempt = self.event_id
        try:
            if vision.lift_qr == "off":
                resolved = await vision.execute(self, vision, found, image, plan, zone)
            else:
                resolved = await vision.execute(self, vision, found, image, plan, zone, belt_reading=belt_reading)
        except asyncio.CancelledError:
            if self.event_id == attempt:
                self._finish_pick("interrupted")
            raise
        except Exception:
            if self.event_id == attempt:
                self._finish_pick("failed")
            raise
        final_zone = resolved or zone
        if self.vision is vision:
            if isinstance(self.target, dict):
                self.target["zone"] = final_zone
            if final_zone in {"BAC", "TRUNG", "NAM", "ERR"}:
                self._resolve_pick(belt_reading or vision.lifted_reading, final_zone)
            self._finish_pick("failed" if final_zone == "RETRY" else "success")
            if final_zone == "RETRY":
                retry_msg = "Chưa nhấc được hộp lên khỏi băng · tay đã về HOME, tự động chạy tiếp Auto."
                if self.report:
                    self.report(retry_msg)
                self._resume_ir_cycle(retry_msg)
                return
            self.completed += 1
            if getattr(vision, "continuous", True):
                done_msg = f"Đã mở kẹp tại khay {final_zone} và về HOME (lượt #{self.completed}). Đang tiếp tục Auto chờ kiện tiếp theo."
                if self.report:
                    self.report(done_msg)
                self._resume_ir_cycle(done_msg)
                return
            self.stop(send_stop=False)
            self.state = "finished"
            self.message = f"Đã mở kẹp tại khay {final_zone} và về HOME. Băng đã dừng."
            if self.report:
                self.report(self.message)

    async def locate_and_pick(self, vision: PickVision | SamplePickVision | TaughtLine | BoxLine):
        try:
            # Let the conveyor coast to rest and require two independent post-stop frames.
            settle = time.time() + (.14 if self.use_ir else SETTLE_SECONDS)
            deadline = time.monotonic() + (9 if isinstance(vision, BoxLine) else LOCATE_TIMEOUT_SECONDS)
            ir_fallback_at = time.monotonic() + 3.5 if (isinstance(vision, BoxLine) and getattr(vision, "continuous", True)) else None
            previous = None
            candidate = None
            stable_since = None
            stable_frames = 0
            last_frame_time = settle
            misses = 0
            multi_hits = 0
            last_image = None
            last_belt = None
            problem = "Camera chưa có khung hình mới sau khi dừng."

            def _grasp_raw_center(prev_f, curr_f, avg_center):
                if curr_f.get("grasp_center_px") is not None:
                    if prev_f and prev_f.get("grasp_center_px") is not None:
                        return [(a + b) / 2 for a, b in zip(prev_f["grasp_center_px"], curr_f["grasp_center_px"])]
                    return list(curr_f["grasp_center_px"])
                if not curr_f.get("aligned", True):
                    return avg_center
                return (
                    np.asarray(curr_f["raw"], float).mean(axis=0).tolist()
                    if curr_f.get("raw") is not None else avg_center
                )
            while time.monotonic() < deadline:
                await asyncio.sleep(.025 if self.use_ir else .08)
                if self.camera_uid() != vision.setup.camera_uid:
                    self.stop("Camera gắp đã thay đổi.")
                    return
                jpeg, frame_time, *detail = self.frame()
                if jpeg is None or time.time()-frame_time > CAMERA_MAX_AGE:
                    if isinstance(vision, BoxLine) and getattr(vision, "continuous", True):
                        problem = self.message = "Đang chờ khung hình mới từ Camera 1…"
                        continue
                    self.stop("Camera không có ảnh mới sau khi dừng băng.")
                    return
                if frame_time < last_frame_time + (.065 if self.use_ir else .12):
                    continue
                last_frame_time = frame_time
                image = await asyncio.to_thread(decode_jpeg, jpeg)
                last_image = image
                found = await asyncio.to_thread(vision.locate, image)
                if isinstance(found, dict) and found.get("belt") and found["belt"].get("visible"):
                    last_belt = found["belt"]
                if isinstance(vision, (TaughtLine, BoxLine)) and TaughtLine.ambiguous_reflection(found):
                    previous = None
                    stable_since = None
                    stable_frames = 0
                    problem = self.message = "Đang kiểm tra lại vùng phản sáng hoặc vật thứ hai."
                    continue
                if isinstance(vision, (TaughtLine, BoxLine)) and found["status"] == "scene_changed":
                    if isinstance(vision, BoxLine):
                        vision.diagnose("alignment", found)
                    # Let vibrations settle without disarming Auto or resuming the belt.
                    previous = None
                    stable_since = None
                    stable_frames = 0
                    problem = found["message"]
                    self.message = "Đang tự căn lại ảnh. " + problem
                    continue
                if isinstance(vision, BoxLine) and found["status"] == "multiple":
                    vision.diagnose("multiple", found)
                    multi_hits += 1
                    if multi_hits < 3 or getattr(vision, "continuous", True):
                        previous = None
                        stable_since = None
                        stable_frames = 0
                        problem = self.message = found.get("message") or VISION_ERRORS["multiple"]
                        continue
                else:
                    multi_hits = 0
                if isinstance(vision, BoxLine) and found["status"] in {"unsuitable", "partial", "empty"}:
                    previous = None
                    stable_since = None
                    stable_frames = 0
                    problem = self.message = (
                        "IR đang có vật · camera đang tìm góc gắp…"
                        if getattr(vision, "continuous", True)
                        else (found.get("message") or VISION_ERRORS.get(found["status"], "Chưa thấy trọn hộp."))
                    )
                    if ir_fallback_at is not None and time.monotonic() >= ir_fallback_at and last_belt and last_image is not None:
                        edges = last_belt["edges_px"]
                        fb_cx = float(edges["left"] + 0.45 * max(1.0, edges["right"] - edges["left"]))
                        fb_cy = float(edges["top"] + 0.22 * max(1.0, edges["bottom"] - edges["top"]))
                        fb_center = [fb_cx, fb_cy]
                        fb_found = dict(
                            status="located", center_px=fb_center, grasp_center_px=fb_center,
                            aligned=False, belt=last_belt, clipped_top=True, belt_only_fallback=True,
                        )
                        plan = vision.predict(
                            fb_center, aligned=False, belt=last_belt, raw_center=fb_center, found=fb_found, strict=False,
                        )
                        if self.report:
                            self.report("Camera chưa bắt rõ hộp sau 3,5s · tự động gắp theo điểm dừng IR và nâng đọc QR.")
                        target_zone = None if vision.lift_qr == "fallback" else ("ERR" if vision.validated_err_target() is not None else None)
                        try:
                            await self._execute_box(vision, fb_found, last_image, plan, fb_center, target_zone, belt_reading=None)
                        except ValueError as exc:
                            if self.vision is vision and self.connected():
                                self._resume_ir_cycle(f"{exc} · Đang chạy tiếp Auto…")
                        return
                    continue
                if found["status"] in {"size_changed", "scene_changed", "model_unavailable", "multiple", "unsuitable"}:
                    if isinstance(vision, BoxLine) and getattr(vision, "continuous", True):
                        problem = self.message = found.get("message") or VISION_ERRORS.get(found["status"], "Đang chờ khung hình ổn định.")
                        continue
                    self.stop(found.get("message") or VISION_ERRORS.get(found["status"], "Không xác nhận được vật."))
                    return
                if found["status"] != "located":
                    problem = found.get("message") or VISION_ERRORS[found["status"]]
                    previous = None
                    stable_since = None
                    stable_frames = 0
                    continue
                stable = previous is not None and stable_target(previous, found, vision.setup.frame_size[0])
                if not stable:
                    candidate = None
                    stable_since = None
                    stable_frames = 0
                else:
                    stable_frames += 1
                    if stable_since is None:
                        stable_since = time.monotonic()
                if isinstance(vision, BoxLine) and stable and stable_frames >= 2:
                    gate_center = [(x + y) / 2 for x, y in zip(previous["center_px"], found["center_px"])]
                    gate_raw = _grasp_raw_center(previous, found, gate_center)
                    try:
                        vision.predict(
                            gate_center, aligned=found.get("aligned", True),
                            belt=found.get("belt"), raw_center=gate_raw, found=found,
                            strict=not getattr(vision, "continuous", True),
                        )
                    except DifficultAngleError as exc:
                        callback = getattr(vision, "on_difficult_angle", None)
                        self.stop(str(exc))
                        if callback:
                            callback(vision, exc, found)
                        return
                    except ValueError as exc:
                        vision.diagnose("position", found)
                        self.stop(str(exc))
                        return
                try:
                    contour = found.pop("parcel")
                    if isinstance(vision, BoxLine) and misses >= 2 and misses % 4:
                        reading = await asyncio.to_thread(read_zone, image, contour, None, True)
                    else:
                        reading = await asyncio.to_thread(read_zone, image, contour, detail[0] if detail else None)
                    if reading is None and isinstance(vision, BoxLine):
                        misses += 1
                        if misses >= 2:
                            vision.diagnose("qr", found)
                            if misses % 4 == 0:
                                enhanced = await asyncio.to_thread(vision.enhanced, image)
                                reading = await asyncio.to_thread(read_zone, enhanced, contour, None, True)
                except ValueError as exc:
                    if isinstance(vision, BoxLine) and vision.validated_err_target() is not None:
                        candidate = None
                        reading = None
                        misses += 1
                    else:
                        self.stop(str(exc))
                        return
                if self.vision is not vision or self.state != "locating":
                    return
                max_decode_age = 1.5 if isinstance(vision, BoxLine) else (.5 if self.use_ir else 1.5)
                if time.time() - frame_time > max_decode_age:
                    problem = "Khung hình định vị đã quá cũ."
                    previous = None
                    stable_since = None
                    stable_frames = 0
                    continue
                if reading is not None and candidate is not None and reading != candidate:
                    if isinstance(vision, BoxLine) and vision.validated_err_target() is not None:
                        candidate = None
                        reading = None
                        misses += 1
                    else:
                        self.stop("Mã trên hai ảnh không trùng nhau. Dừng để kiểm tra tem.")
                        return
                if reading is None:
                    box_err_target = vision.validated_err_target() if isinstance(vision, BoxLine) else None
                    eff_delay = 0.25 if (isinstance(vision, BoxLine) and found.get("clipped_top")) else (
                        vision.lift_qr_delay if isinstance(vision, BoxLine) else 2.0
                    )
                    can_route_unreadable = (
                        isinstance(vision, BoxLine)
                        and (vision.lift_qr == "fallback" or (vision.lift_qr == "off" and box_err_target is not None))
                        and stable and stable_frames >= 2 and stable_since is not None
                        and time.monotonic() - stable_since >= eff_delay
                    )
                    if can_route_unreadable:
                        if not self.connected() or self.camera_uid() != vision.setup.camera_uid:
                            self.stop("Mất kết nối hoặc camera đã đổi.")
                            return
                        center = [(x + y) / 2 for x, y in zip(previous["center_px"], found["center_px"])]
                        raw_center = _grasp_raw_center(previous, found, center)
                        try:
                            plan = vision.predict(
                                center, aligned=found.get("aligned", True),
                                belt=found.get("belt"), raw_center=raw_center, found=found,
                                strict=not getattr(vision, "continuous", True),
                            )
                        except DifficultAngleError as exc:
                            callback = getattr(vision, "on_difficult_angle", None)
                            self.stop(str(exc))
                            if callback:
                                callback(vision, exc, found)
                            return
                        except ValueError as exc:
                            vision.diagnose("position", found)
                            previous = found
                            problem = self.message = str(exc)
                            continue
                        if vision.lift_qr == "fallback":
                            if self.report:
                                suffix = (
                                    "nâng lên đọc lại QR (không đọc được sẽ chuyển khay ERR)."
                                    if box_err_target is not None
                                    else "vị trí ổn định trong 8 px, thử nâng tại lift để đọc lại QR."
                                )
                                self.report(f"Chưa rõ QR sau {eff_delay:.1f} s trên băng · {suffix}")
                            vision.diagnose("cycle", found)
                            try:
                                await self._execute_box(vision, found, image, plan, center, None, belt_reading=None)
                            except ValueError as exc:
                                if getattr(vision, "continuous", True) and self.vision is vision and self.connected():
                                    if self.report:
                                        self.report(f"{exc} · Auto tự tiếp tục chờ kiện tiếp theo.")
                                    self._resume_ir_cycle(f"{exc} · Đang chạy tiếp Auto…")
                                else:
                                    self.stop(str(exc))
                            return
                        if self.report:
                            self.report(
                                f"Chưa đọc được QR sau {eff_delay:.1f} s trên băng · "
                                "chuyển mặc định sang khay ERR để xử lý lại."
                            )
                        vision.diagnose("cycle", found)
                        try:
                            await self._execute_box(vision, found, image, plan, center, "ERR", belt_reading=None)
                        except ValueError as exc:
                            if getattr(vision, "continuous", True) and self.vision is vision and self.connected():
                                if self.report:
                                    self.report(f"{exc} · Auto tự tiếp tục chờ kiện tiếp theo.")
                                self._resume_ir_cycle(f"{exc} · Đang chạy tiếp Auto…")
                            else:
                                self.stop(str(exc))
                        return
                    problem = self.message = QR_RETRY_MESSAGE
                    previous = found
                    continue
                if candidate is None:
                    candidate = reading
                    previous = found
                    self.message = "Đang xác nhận mã 1/2 trên kiện đã dừng."
                    problem = QR_RETRY_MESSAGE
                    continue
                zone = reading[0]
                if not self.connected() or self.camera_uid() != vision.setup.camera_uid:
                    self.stop("Mất kết nối hoặc camera đã đổi.")
                    return
                if self.use_ir:
                    self.qr_ms = round(1000*(time.monotonic()-self.held_at))
                    if self.report:
                        self.report(f"Đọc mã {zone} sau khi dừng IR · {self.qr_ms} ms")
                try:
                    if isinstance(vision, TaughtLine):
                        found = vision.combine(previous, found)
                    if isinstance(vision, BoxLine):
                        center = [(x+y)/2 for x,y in zip(previous["center_px"],found["center_px"])]
                        raw_center = _grasp_raw_center(previous, found, center)
                        try:
                            plan = vision.predict(
                                center, aligned=found.get("aligned", True),
                                belt=found.get("belt"), raw_center=raw_center, found=found,
                                strict=not getattr(vision, "continuous", True),
                            )
                        except DifficultAngleError as exc:
                            callback = getattr(vision, "on_difficult_angle", None)
                            self.stop(str(exc))
                            if callback:
                                callback(vision, exc, found)
                            return
                        except ValueError as exc:
                            vision.diagnose("position", found)
                            previous = found
                            problem = self.message = str(exc)
                            continue
                        vision.diagnose("cycle", found)
                        try:
                            await self._execute_box(
                                vision, found, image, plan, center, zone,
                                belt_reading=reading,
                            )
                        except ValueError as exc:
                            if getattr(vision, "continuous", True) and self.vision is vision and self.connected():
                                if self.report:
                                    self.report(f"{exc} · Auto tự tiếp tục chờ kiện tiếp theo.")
                                self._resume_ir_cycle(f"{exc} · Đang chạy tiếp Auto…")
                            else:
                                self.stop(str(exc))
                        return
                    sequence = vision.sequence(found, zone)
                except ValueError as exc:
                    self.stop(str(exc))
                    return
                command = f"SORT:PICK:{sequence}"
                if isinstance(vision, TaughtLine) and vision.store is not None:
                    trial = AutoTrial(vision, found, jpeg, frame_time, zone)
                    if self.guided:
                        try:
                            await asyncio.to_thread(trial.prepare)
                            trial.visual = await asyncio.to_thread(VisualCheck, trial)
                        except ValueError as exc:
                            self.stop(str(exc))
                            return
                        if self.vision is not vision or self.state != "locating":
                            return
                        if (not self.connected() or self.camera_uid() != vision.setup.camera_uid
                                or not 0 <= time.time() - frame_time < .5):
                            previous = None
                            problem = "Cần ảnh định vị mới trước khi hạ kẹp."
                            continue
                        command = f"SORT:GUIDE:{trial.visual.token}:{sequence}"
                    try:
                        vision.history.record(trial, "pending", "Đang thực hiện chu trình.")
                    except Exception:
                        logger.exception("Could not open Auto attempt")
                        self.stop("Không ghi được nhật ký. Chưa gửi lệnh gắp.")
                        return
                    self.learning = trial
                if self.send(command):
                    self.target = {**found, "zone": zone}
                    self.state, self.message = "picking", f"Đang chạy chuỗi gắp thả vào khay {zone}."
                    self._begin_pick(reading, zone, frame_time)
                    if isinstance(vision,TaughtLine):
                        if self.learning is not None:
                            self.learning_task = asyncio.create_task(self._watch_learning(self.learning))
                        self.message = f"QR {zone} · {self.qr_ms} ms · Đang gắp tới điểm thả chung."
                    self.deadline = time.monotonic() + (70 if isinstance(vision,TaughtLine) else PICK_TIMEOUT_SECONDS)
                else:
                    self.stop("Không gửi được chuỗi gắp đến ESP32.")
                return
            if isinstance(vision, BoxLine) and getattr(vision, "continuous", True) and self.vision is vision and self.connected():
                if self.report:
                    self.report(f"{problem} · Không tự dừng, tiếp tục chạy Auto chờ kiện.")
                self._resume_ir_cycle("Đang tiếp tục chạy Auto chờ kiện tiếp theo…")
                return
            self.stop("Chưa xác nhận được mã trên hai ảnh. Đã dừng Auto." if problem == QR_RETRY_MESSAGE else problem)
        except Exception:
            logger.exception("Automatic picking failed")
            if isinstance(vision, BoxLine) and getattr(vision, "continuous", True) and self.vision is vision and self.connected():
                if self.report:
                    self.report("Lỗi xử lý tạm thời · không tự dừng Auto, tiếp tục chạy chờ kiện.")
                self._resume_ir_cycle("Đang tiếp tục chạy Auto chờ kiện tiếp theo…")
                return
            self.stop("Lỗi xử lý định vị. Xem log máy chủ.")
