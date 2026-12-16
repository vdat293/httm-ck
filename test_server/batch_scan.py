"""Read-only automatic classification. One tracker and one worker per run."""
import asyncio
import logging
import time

from test_server.detach import ParcelTracker, analyze_detach_frame
from test_server.picking import decode_jpeg
from test_server.detail_qr import detail_codes

ZONES_VI = {"BAC": "Miền Bắc", "TRUNG": "Miền Trung", "NAM": "Miền Nam", "ERROR": "Cần kiểm tra"}


class BatchScan:
    def __init__(self, camera, log):
        self.camera = camera
        self.log = log
        self.task = None
        self.slot = 0
        self.objects = []
        self.size = None
        self.count = 0
        self.message = ""
        self.seen = {}

    @property
    def active(self):
        return self.task is not None

    def start(self, slot):
        if self.active:
            raise ValueError("Camera đang đọc mã.")
        uid, jpeg, ts, *_ = self.camera(slot)
        if not uid or not jpeg or time.time() - ts > 1:
            raise ValueError("Camera chưa có ảnh mới.")
        self.slot, self.count, self.seen = slot, 0, {}
        self.objects, self.size = [], None
        self.message = "Đang đọc QR."
        self.log(f"Đang đọc QR trên camera {slot+1}.")
        self.task = asyncio.create_task(self.run(uid))

    def stop(self, reason="Đã dừng đọc QR."):
        if self.task:
            task, self.task = self.task, None
            if task is not asyncio.current_task():
                task.cancel()
            self.objects = []
            self.message = reason
            self.log(reason)

    def record(self, result, ts):
        self.size = result["frame_size"]
        self.objects = []
        self.seen = {k: t for k, t in self.seen.items() if ts-t < 4}
        for parcel in result["objects"]:
            if parcel.get("partial") and parcel.get("binding_state") != "locked":
                self.objects.append(dict(obb=parcel.get("obb"), state="partial",
                                         label="Đã thấy vật sát mép · Cần thấy đủ QR"))
                continue
            state = parcel["binding_state"]
            code = parcel.get("tracking_code")
            zone = ZONES_VI.get(parcel.get("zone"), "Cần kiểm tra")
            done = state in {"locked", "damaged"}
            label = f"{code or 'Kiện ' + str(parcel['track_id'])} · {zone}" if done else "Đang đọc mã"
            if state == "failed":
                label = "Chưa rõ QR · Đang đọc lại"
            self.objects.append(dict(obb=parcel.get("obb"), label=label, state=state))
            if not done:
                continue
            key = ("code", code) if code else ("track", parcel["track_id"])
            if key not in self.seen:
                self.count += 1
                self.log(f"#{self.count:03} · {label}")
            self.seen[key] = ts

    async def run(self, uid):
        tracker = ParcelTracker(expire_seconds=1.1)
        last = 0
        retry_at = {}
        first = True
        try:
            while True:
                await asyncio.sleep(.04)
                current, jpeg, ts, *detail = self.camera(self.slot)
                if current != uid or not jpeg or time.time()-ts > 1.5:
                    self.stop("Đã dừng quét vì camera thay đổi hoặc mất ảnh.")
                    return
                if ts <= last:
                    continue
                last = ts
                for track, deadline in list(retry_at.items()):
                    if ts >= deadline:
                        tracker.rescan(track)
                        del retry_at[track]
                image = await asyncio.to_thread(decode_jpeg, jpeg)
                if image is None:
                    self.stop("Không đọc được khung hình.")
                    return
                # Give the panel a decoded label before waiting for box tracking.
                # Motion always obtains independent frames after the IR hold.
                if first and detail and detail[0]:
                    size = image.shape[1::-1]
                    codes = await asyncio.to_thread(detail_codes, detail[0], size)
                    if self.camera(self.slot)[0] == uid and time.time()-ts < .8:
                        self.record({"frame_size":size, "objects":[
                            dict(track_id=i, binding_state="locked", tracking_code=c.tracking_code,
                                 zone=c.zone, obb=c.bbox) for i,c in enumerate(codes) if c.tracking_code
                        ]},ts)
                first = False
                result = await asyncio.to_thread(analyze_detach_frame, image, detector="yolo", tracker=tracker,
                                                 confirm_reads=2, max_attempts=6,
                                                 detail=detail[0] if detail else None, min_confidence=.60, line_scan=True)
                for parcel in result["objects"]:
                    state = parcel["binding_state"]
                    if state in ("locked", "failed"):
                        retry_at.setdefault(parcel["track_id"], ts + (8 if state == "locked" else .15))
                if time.time()-ts <= 1.5 and self.camera(self.slot)[0] == uid:
                    self.record(result, ts)
        except Exception:
            logging.exception("Batch scan failed")
            self.stop("Lỗi nhận diện. Đã dừng đọc QR.")
