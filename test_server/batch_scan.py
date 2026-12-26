"""Read-only automatic classification. One tracker and one worker per run."""
import asyncio
import logging
import math
import time
import uuid
from collections import deque

from test_server.detach import ParcelTracker, analyze_detach_frame
from test_server.picking import decode_jpeg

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
        self.latest = None
        self.zone_counts = dict.fromkeys(ZONES_VI, 0)
        self.recent = deque(maxlen=50)
        self.persist = None
        self.events = {}
        self.pending = {}
        self.unreadable = {}
        self.empty_since = None
        self.confirmed_tracks = set()
        self.last_single = None
        self.box_attempt = None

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
        self.zone_counts = dict.fromkeys(ZONES_VI, 0)
        self.recent.clear()
        self.confirmed_tracks.clear()
        self.last_single = self.box_attempt = None
        self.events.clear()
        self.pending.clear()
        self.unreadable.clear()
        self.latest = None
        self.empty_since = None
        self.objects, self.size = [], None
        self.message = "Đang đọc QR."
        self.log(f"Đang đọc QR trên camera {slot+1}.")
        self.task = asyncio.create_task(self.run(uid))

    def stop(self, reason="Đã dừng đọc QR."):
        if self.task:
            self._flush_errors(float("inf"))
            task, self.task = self.task, None
            if task is not asyncio.current_task():
                task.cancel()
            self.objects = []
            self.latest = None
            self.message = reason
            self.log(reason)

    def _flush_errors(self, ts):
        # Give the tracker a chance to recover before raising an unreadable alert.
        for track, (first, parcel, jpeg) in list(self.pending.items()):
            if ts - first >= 1:
                self.pending.pop(track)
                self._accept(parcel, first, jpeg)

    def _accept(self, parcel, ts, jpeg):
        code = parcel.get("tracking_code")
        track = ("track", parcel.get("track_id"))
        key = ("code", code) if code else track
        if key not in self.seen:
            region = parcel.get("zone")
            state = parcel["binding_state"]
            if state in ("failed", "damaged") or region not in self.zone_counts:
                region = "ERROR"
            reason = parcel.get("zone_reason") or ""
            method = reason.removeprefix("DECODED_")
            if state == "damaged":
                method = reason = "DAMAGED"
            elif method not in ("QR", "BARCODE", "OCR"):
                method = "QR" if code else "UNREADABLE"
            if region == "ERROR" and (not reason or reason.startswith("DECODED_")):
                reason = "INVALID_ZONE" if code else "UNREADABLE"
            if code and track in self.unreadable:
                number = self.unreadable.pop(track)
                event = self.events[track]
                self.events[key] = event
                self.seen[key] = ts
                self.zone_counts["ERROR"] -= 1
                self.zone_counts[region] += 1
                for item in self.recent:
                    if item["number"] == number:
                        item.update(code=code, zone=region)
                        break
                if self.count == number:
                    self.latest = dict(tracking_code=code, zone=region, shipment=parcel.get("shipment") or {})
                if self.persist:
                    self.persist("recover_code", event, code, region, reason, method, ts)
                self.log(f"#{number:03} · Đã đọc lại {code} · {ZONES_VI[region]}")
                return
            self.count += 1
            if state == "failed" and not code:
                self.unreadable[track] = self.count
            self.zone_counts[region] += 1
            self.recent.appendleft(dict(number=self.count, code=code, zone=region, at=ts))
            self.latest = dict(tracking_code=code, zone=region, shipment=parcel.get("shipment") or {})
            self.log(f"#{self.count:03} · {code or 'Kiện ' + str(track[1])} · {ZONES_VI[region]}")
            event = uuid.uuid4().hex
            self.events[key] = event
            if self.persist:
                self.persist("scan", event, ts, code, region, reason, method, jpeg)
        self.seen[key] = ts

    def begin_box(self, attempt, center, stamp):
        # Only reuse an unreadable scan for one recent, spatially matching box.
        # The gripper and lifted label must not become new conveyor tracks.
        track, jpeg = attempt, None
        if self.last_single:
            ts, obj, frame = self.last_single
            xy = obj.get("center_px")
            if (xy is not None and center is not None and 0 <= stamp - ts <= 1.5
                    and len(xy) == len(center) == 2 and math.dist(xy, center) <= 25):
                track, jpeg = obj["track_id"], frame
        self.box_attempt = (attempt, track, jpeg)
        self.objects = []

    def finish_box(self, attempt, code, zone, stamp, shipment):
        if not self.box_attempt or self.box_attempt[0] != attempt:
            return None
        _, track, jpeg = self.box_attempt
        self.pending.pop(track, None)
        region = "ERROR" if zone == "ERR" else zone
        self._accept(dict(track_id=track, tracking_code=code, zone=region, shipment=shipment,
                          binding_state="locked" if code else "failed",
                          zone_reason="DECODED_QR" if code else "UNREADABLE"), stamp, jpeg)
        return self.events.get(("code", code) if code else ("track", track))

    def record(self, result, ts, jpeg=None):
        if self.box_attempt:
            return
        objects = result["objects"]
        self.last_single = None
        if len(objects) == 1 and objects[0].get("track_id") is not None:
            self.last_single = ts, objects[0], jpeg
        self.size = result["frame_size"]
        self.objects = []
        # A rescan is not another shipment. Re-arm only after the field clears.
        if result["objects"]:
            self.empty_since = None
        elif self.empty_since is None:
            self.empty_since = ts
        elif ts - self.empty_since >= .6:
            self._flush_errors(float("inf"))
            self.seen.clear()
            self.confirmed_tracks.clear()
        # Bound memory even if the belt never fully clears.
        while len(self.seen) > 256:
            del self.seen[min(self.seen, key=self.seen.get)]
        self.events = {k: value for k, value in self.events.items() if k in self.seen}
        self.unreadable = {k: value for k, value in self.unreadable.items() if k in self.seen}
        # A failed rescan of a confirmed track is not a new error parcel.
        self.confirmed_tracks.intersection_update(p.get("track_id") for p in result["objects"])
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
            if state == "scanning" and parcel.get("confirm_count"):
                label = f"Đang xác nhận mã {parcel['confirm_count']}/{parcel['confirm_reads']}"
            if state == "failed":
                label = ("Mã mâu thuẫn · Đang đọc lại" if parcel.get("zone_reason") == "CONFLICT_CODES"
                         else "Chưa rõ QR · Đang đọc lại")
                track = parcel["track_id"]
                if ("track", track) in self.seen:
                    self.seen["track", track] = ts
                elif track not in self.confirmed_tracks:
                    self.pending.setdefault(track, (ts, parcel, jpeg))
            self.objects.append(dict(obb=parcel.get("obb"), label=label, state=state,
                                     confirm_count=parcel.get("confirm_count", 0),
                                     confirm_reads=parcel.get("confirm_reads", 2)))
            if not done:
                continue
            if code and parcel.get("track_id") is not None:
                self.confirmed_tracks.add(parcel["track_id"])
            self.pending.pop(parcel.get("track_id"), None)
            self._accept(parcel, ts, jpeg)
        self._flush_errors(ts)

    async def run(self, uid):
        tracker = ParcelTracker(expire_seconds=1.1)
        last = 0
        retry_at = {}
        previous_ids = set()
        try:
            while True:
                await asyncio.sleep(.04)
                current, jpeg, ts, *detail = self.camera(self.slot)
                if current != uid or not jpeg or time.time()-ts > 1.5:
                    self.stop("Đã dừng quét vì camera thay đổi hoặc mất ảnh.")
                    return
                if self.box_attempt or ts <= last:
                    continue
                if last and ts - last > tracker.expire_seconds:
                    retry_at.clear()
                last = ts
                for track, deadline in list(retry_at.items()):
                    if ts >= deadline:
                        tracker.rescan(track)
                        del retry_at[track]
                image = await asyncio.to_thread(decode_jpeg, jpeg)
                if image is None:
                    self.stop("Không đọc được khung hình.")
                    return
                result = await asyncio.to_thread(analyze_detach_frame, image, detector="yolo", tracker=tracker,
                                                 confirm_reads=2, max_attempts=6, frame_time=ts,
                                                 detail=detail[0] if detail else None, min_confidence=.60, line_scan=True)
                visible = {obj["track_id"] for obj in result["objects"]}
                for missing in previous_ids - visible:
                    tracker.rescan(missing)
                previous_ids = visible
                retry_at = {key: value for key, value in retry_at.items() if key in visible}
                for parcel in result["objects"]:
                    state = parcel["binding_state"]
                    if state in ("locked", "failed"):
                        retry_at.setdefault(parcel["track_id"], ts + (8 if state == "locked" else .15))
                if time.time()-ts <= 1.5 and self.camera(self.slot)[0] == uid:
                    self.record(result, ts, jpeg)
        except Exception:
            logging.exception("Batch scan failed")
            self.stop("Lỗi nhận diện. Đã dừng đọc QR.")
