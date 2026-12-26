"""Object detection + bounded QR/Barcode decoding + live QR box tracking for /detach."""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np

from backend.app.ai.decoder import (
    OBB_CODE_CLASSES,
    DecodedParcel,
    _load_obb_model,
    _obb_lock,
)
from test_server.detail_qr import detail_codes, preview_codes as decode_image_codes
from test_server.belt_detection import BeltVision, ParcelOBBLocator, belt_glare
from test_server.box_line import BoxLine, detect_belt_geometry
from test_server.picking import ZONES, PickSetup, PickVision


def _serialize_code(code: DecodedParcel, *, match_score: float | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "type": code.detect_method,
        "symbology": code.symbology,
        "payload": code.raw_payload,
        "payload_format": code.payload_format,
        "tracking_code": code.tracking_code,
        "zone": code.zone,
        "shipment": code.shipment_details(),
        "bbox": [[int(x), int(y)] for x, y in code.bbox] if code.bbox else None,
    }
    if match_score is not None:
        data["match_score"] = round(float(match_score), 3)
    return data


def _bbox_iou(a: list[int], b: list[int]) -> float:
    ix1 = max(a[0], b[0])
    iy1 = max(a[1], b[1])
    ix2 = min(a[2], b[2])
    iy2 = min(a[3], b[3])
    iw = max(0, ix2 - ix1)
    ih = max(0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    area_a = max(1, (a[2] - a[0]) * (a[3] - a[1]))
    area_b = max(1, (b[2] - b[0]) * (b[3] - b[1]))
    return inter / float(area_a + area_b - inter)


def _expand_polygon(pts: np.ndarray, margin_px: float) -> np.ndarray:
    center = pts.mean(axis=0, keepdims=True)
    vecs = pts - center
    norms = np.linalg.norm(vecs, axis=1, keepdims=True)
    norms = np.where(norms < 1e-6, 1.0, norms)
    return pts + vecs / norms * margin_px


def _code_containment_score(
    code_bbox: list[tuple[int, int]] | list[list[int]] | None,
    parcel: dict[str, Any],
    *,
    expand_px: float = 12.0,
) -> float:
    """Return [0..1] score measuring how strongly a code polygon lies inside a parcel."""
    if not code_bbox:
        return 0.0
    c_pts = np.asarray(code_bbox, dtype=np.float32).reshape(-1, 2)
    cx, cy = float(c_pts[:, 0].mean()), float(c_pts[:, 1].mean())

    obb = parcel.get("obb")
    px1, py1, px2, py2 = parcel["bbox"]
    if obb and len(obb) == 4:
        poly = _expand_polygon(np.asarray(obb, dtype=np.float32).reshape(4, 2), expand_px)
    else:
        poly = np.array(
            [
                [px1 - expand_px, py1 - expand_px],
                [px2 + expand_px, py1 - expand_px],
                [px2 + expand_px, py2 + expand_px],
                [px1 - expand_px, py2 + expand_px],
            ],
            dtype=np.float32,
        )

    center_dist = float(cv2.pointPolygonTest(poly, (cx, cy), True))
    corners_inside = sum(
        1 for x, y in c_pts if cv2.pointPolygonTest(poly, (float(x), float(y)), False) >= 0
    )
    corner_ratio = corners_inside / max(1, len(c_pts))

    cx1, cy1 = float(c_pts[:, 0].min()), float(c_pts[:, 1].min())
    cx2, cy2 = float(c_pts[:, 0].max()), float(c_pts[:, 1].max())
    c_area = max(1.0, (cx2 - cx1 + 1.0) * (cy2 - cy1 + 1.0))
    ix1 = max(cx1, px1 - expand_px)
    iy1 = max(cy1, py1 - expand_px)
    ix2 = min(cx2, px2 + expand_px)
    iy2 = min(cy2, py2 + expand_px)
    box_ratio = (
        max(0.0, ix2 - ix1 + 1.0) * max(0.0, iy2 - iy1 + 1.0) / c_area
        if ix2 >= ix1 and iy2 >= iy1
        else 0.0
    )

    if center_dist >= 0:
        return min(1.0, 0.55 + 0.45 * max(corner_ratio, box_ratio))
    if corner_ratio >= 0.5 and box_ratio >= 0.45:
        return min(0.85, 0.4 + 0.45 * box_ratio)
    return 0.0


def _detect_live_code_boxes(image: np.ndarray, *, conf: float = 0.35) -> list[dict[str, Any]]:
    """Fast box-only QR/Barcode OBB detection (no zxingcpp decode) for live visual feedback."""
    model = _load_obb_model()
    if model is None:
        return []
    with _obb_lock:
        try:
            preds = model.predict(image, conf=conf, imgsz=640, verbose=False)
        except Exception:
            return []
    if not preds or preds[0].obb is None or len(preds[0].obb) == 0:
        return []
    obb = preds[0].obb
    polys = obb.xyxyxyxy.cpu().numpy()
    classes = obb.cls.cpu().numpy().astype(int)
    confs = obb.conf.cpu().numpy()
    h, w = image.shape[:2]
    boxes: list[dict[str, Any]] = []
    for poly, cls_id, score in zip(polys, classes, confs):
        if int(cls_id) not in OBB_CODE_CLASSES:
            continue
        pts = [
            [int(np.clip(round(x), 0, w - 1)), int(np.clip(round(y), 0, h - 1))]
            for x, y in poly
        ]
        boxes.append(
            {
                "class": "qr_code" if int(cls_id) == 2 else "barcode",
                "bbox": pts,
                "confidence": round(float(score), 3),
                "source": "live_obb",
            }
        )
    return boxes


def _detect_parcels(
    image: np.ndarray,
    *,
    belt_vision: BeltVision | None = None,
    pick_setup: PickSetup | None = None,
    detector: str = "hybrid",
) -> list[dict[str, Any]]:
    yolo = ParcelOBBLocator.default()
    quad = belt_vision.points if belt_vision is not None else None
    parcels: list[dict[str, Any]] = []

    if detector in {"yolo", "hybrid"} and yolo.available:
        yres = yolo.locate(image, quad=quad, allow_multiple=True, include_contour=False)
        for obj in yres.get("objects", []):
            parcels.append(dict(obj))

    if detector == "background" or (detector == "hybrid" and belt_vision is not None):
        bres = (
            belt_vision.locate(image, allow_multiple=True, include_contour=False)
            if belt_vision is not None
            else {"status": "no_background", "objects": []}
        )
        if detector == "background":
            parcels = [dict(obj) for obj in bres.get("objects", [])]
        elif bres.get("status") in {"located", "partial", "multiple"}:
            for bobj in bres.get("objects", []):
                if not any(_bbox_iou(bobj["bbox"], yobj["bbox"]) >= 0.25 for yobj in parcels):
                    obj = dict(bobj)
                    obj.setdefault("parcel_class", "parcel_ok")
                    parcels.append(obj)

    parcels.sort(key=lambda item: (item["center_px"][0], item["center_px"][1]))

    pv = PickVision(pick_setup) if pick_setup is not None else None
    for idx, obj in enumerate(parcels):
        obj["index"] = idx
        obj.setdefault("parcel_class", "parcel_ok")
        obj["damaged"] = obj["parcel_class"] == "parcel_damaged"
        if pv is not None:
            ref = obj.get("top_center_px") if pick_setup.light_top and "top_center_px" in obj else obj["center_px"]
            obj["xy_mm"] = [round(v, 1) for v in pv.to_mm(ref)]
        else:
            obj.setdefault("xy_mm", None)
    return parcels


def _resolve_parcel_binding(parcel: dict[str, Any], bound_codes: list[tuple[DecodedParcel, float]]) -> dict[str, Any]:
    """Compute zone, tracking_code, shipment details, and serialized codes for one decode pass."""
    serialized = [_serialize_code(code, match_score=score) for code, score in bound_codes]
    damaged = bool(parcel.get("damaged"))

    zones = {code.zone for code, _ in bound_codes if code.zone in ZONES and code.zone != "ERROR"}
    tracking_codes = [code.tracking_code for code, _ in bound_codes if code.tracking_code]
    unique_tracking = list(dict.fromkeys(tracking_codes))

    shipment: dict[str, Any] = {}
    for code, _ in bound_codes:
        details = code.shipment_details()
        if details:
            shipment = details
            break

    if damaged:
        zone = "ERROR"
        zone_reason = "DAMAGED"
        tracking = unique_tracking[0] if len(unique_tracking) == 1 else None
    elif not bound_codes:
        zone = "ERROR"
        zone_reason = "UNREADABLE"
        tracking = None
    elif len({code.raw_payload for code, _ in bound_codes}) > 1:
        zone, zone_reason, tracking = "ERROR", "CONFLICT_CODES", None
    elif len(zones) == 1 and len(unique_tracking) <= 1:
        zone = next(iter(zones))
        primary = bound_codes[0][0]
        zone_reason = f"DECODED_{primary.detect_method}"
        tracking = unique_tracking[0] if unique_tracking else None
    elif len(zones) > 1 or len(unique_tracking) > 1:
        zone = "ERROR"
        zone_reason = "CONFLICT_CODES"
        tracking = unique_tracking[0] if unique_tracking else None
    else:
        zone = "ERROR"
        zone_reason = "INVALID_ZONE"
        tracking = unique_tracking[0] if unique_tracking else None

    return {
        **parcel,
        "zone": zone,
        "zone_reason": zone_reason,
        "tracking_code": tracking,
        "shipment": shipment,
        "codes": serialized,
        "code_bound": bool(bound_codes and zone_reason.startswith("DECODED_")),
        "binding_source": "live" if bound_codes else "none",
    }


def _dedupe_codes(codes: list[DecodedParcel]) -> list[DecodedParcel]:
    unique: list[DecodedParcel] = []
    for code in codes:
        if any(
            prev.raw_payload == code.raw_payload
            and prev.symbology == code.symbology
            and prev.bbox == code.bbox
            for prev in unique
        ):
            continue
        unique.append(code)
    return unique


def _decode_parcel_roi(image: np.ndarray, parcel: dict[str, Any], detail=None) -> list[tuple[DecodedParcel, float]]:
    """Decode QR/Barcode strictly inside one parcel's padded ROI and project bboxes back."""
    h, w = image.shape[:2]
    x1, y1, x2, y2 = parcel["bbox"]
    pad = 18
    left, top = max(0, x1 - pad), max(0, y1 - pad)
    right, bottom = min(w, x2 + pad), min(h, y2 + pad)
    crop = image[top:bottom, left:right]
    if crop.size == 0 or crop.shape[0] < 24 or crop.shape[1] < 24:
        return []
    matches: list[tuple[DecodedParcel, float]] = []
    high_res = detail_codes(detail, (w,h), (left,top,right,bottom))
    for code in _dedupe_codes(high_res or decode_image_codes(crop)):
        if code.bbox:
            if not high_res:
                code.bbox = [(px + left, py + top) for px, py in code.bbox]
            score = _code_containment_score(code.bbox, parcel, expand_px=0)
            if score < 0.35:
                continue
        else:
            continue
        matches.append((code, score))
    return matches


def _relative_code_offsets(
    codes: list[dict[str, Any]], center_px: list[float]
) -> list[dict[str, Any]]:
    cx, cy = center_px
    rels: list[dict[str, Any]] = []
    for c in codes:
        bbox = c.get("bbox")
        if bbox and len(bbox) == 4:
            rels.append(
                {
                    "class": "qr_code" if c.get("type") == "QR" else "barcode",
                    "offsets": [[float(x) - cx, float(y) - cy] for x, y in bbox],
                }
            )
    return rels


def _project_relative_code_boxes(
    rels: list[dict[str, Any]], center_px: list[float], frame_size: tuple[int, int]
) -> list[dict[str, Any]]:
    cx, cy = center_px
    w, h = frame_size
    projected: list[dict[str, Any]] = []
    for rel in rels:
        pts = [
            [int(np.clip(round(cx + dx), 0, w - 1)), int(np.clip(round(cy + dy), 0, h - 1))]
            for dx, dy in rel["offsets"]
        ]
        projected.append(
            {
                "class": rel["class"],
                "bbox": pts,
                "confidence": None,
                "source": "projected",
            }
        )
    return projected


@dataclass
class _TrackRecord:
    track_id: int
    center_px: list[float]
    bbox: list[int]
    last_seen: float
    seen_frames: int = 1
    binding_state: str = "scanning"  # scanning | locked | failed | damaged
    decode_attempts: int = 0
    confirm_count: int = 0
    votes: dict[tuple[str, str | None, str | None], int] = field(default_factory=dict)
    zone: str = "ERROR"
    zone_reason: str = "UNREADABLE"
    tracking_code: str | None = None
    shipment: dict[str, Any] = field(default_factory=dict)
    codes: list[dict[str, Any]] = field(default_factory=list)
    code_rel_offsets: list[dict[str, Any]] = field(default_factory=list)
    bound_at: float | None = None
    last_decode: float | None = None


class ParcelTracker:
    """Per-camera tracker with bounded decode retries and immutable locking once confirmed."""

    def __init__(
        self,
        *,
        expire_seconds: float = 2.2,
        confirm_reads: int = 2,
        max_attempts: int = 5,
    ) -> None:
        self.expire_seconds = expire_seconds
        self.confirm_reads = max(1, confirm_reads)
        self.max_attempts = max(1, max_attempts)
        self._next_id = 1
        self._tracks: dict[int, _TrackRecord] = {}
        self._lock = threading.Lock()

    def reset(self) -> None:
        with self._lock:
            self._tracks.clear()
            self._next_id = 1

    def rescan(self, track_id: int) -> bool:
        """Unlock a specific track so it performs fresh bounded decoding."""
        with self._lock:
            rec = self._tracks.get(track_id)
            if rec is None:
                return False
            rec.binding_state = "scanning"
            rec.decode_attempts = 0
            rec.confirm_count = 0
            rec.votes.clear()
            rec.zone = "ERROR"
            rec.zone_reason = "UNREADABLE"
            rec.tracking_code = None
            rec.shipment = {}
            rec.codes = []
            rec.code_rel_offsets = []
            rec.bound_at = None
            rec.last_decode = None
            return True

    def associate(
        self,
        parcels: list[dict[str, Any]],
        *,
        now: float | None = None,
        confirm_reads: int | None = None,
        max_attempts: int | None = None,
    ) -> list[tuple[dict[str, Any], _TrackRecord, bool]]:
        """Associate detected parcels to persistent tracks and decide which tracks still need decoding."""
        ts = time.time() if now is None else now
        req_confirm = max(1, self.confirm_reads if confirm_reads is None else confirm_reads)
        req_attempts = max(req_confirm, self.max_attempts if max_attempts is None else max_attempts)

        with self._lock:
            expired = [tid for tid, rec in self._tracks.items() if ts - rec.last_seen > self.expire_seconds]
            for tid in expired:
                del self._tracks[tid]

            unmatched_tracks = set(self._tracks.keys())
            assigned: dict[int, int] = {}
            pairs: list[tuple[float, int, int]] = []

            for idx, obj in enumerate(parcels):
                bx1, by1, bx2, by2 = obj["bbox"]
                diag = math.hypot(bx2 - bx1, by2 - by1)
                max_dist = max(85.0, diag * 0.65)
                for tid in unmatched_tracks:
                    rec = self._tracks[tid]
                    dist = math.dist(obj["center_px"], rec.center_px)
                    iou = _bbox_iou(obj["bbox"], rec.bbox)
                    if dist <= max_dist or iou >= 0.25:
                        pairs.append((dist - iou * 60.0, idx, tid))
            pairs.sort(key=lambda item: item[0])

            used_objs: set[int] = set()
            for _, idx, tid in pairs:
                if idx in used_objs or tid not in unmatched_tracks:
                    continue
                assigned[idx] = tid
                used_objs.add(idx)
                unmatched_tracks.remove(tid)

            matched: list[tuple[dict[str, Any], _TrackRecord, bool]] = []
            for idx, obj in enumerate(parcels):
                tid = assigned.get(idx)
                if tid is None:
                    tid = self._next_id
                    self._next_id += 1
                    rec = _TrackRecord(
                        track_id=tid,
                        center_px=list(obj["center_px"]),
                        bbox=list(obj["bbox"]),
                        last_seen=ts,
                        seen_frames=1,
                    )
                    self._tracks[tid] = rec
                else:
                    rec = self._tracks[tid]
                    rec.center_px = list(obj["center_px"])
                    rec.bbox = list(obj["bbox"])
                    rec.last_seen = ts
                    rec.seen_frames += 1

                if obj.get("damaged"):
                    rec.binding_state = "damaged"
                    rec.zone = "ERROR"
                    rec.zone_reason = "DAMAGED"
                    rec.bound_at = rec.bound_at or ts
                    needs_decode = False
                elif rec.binding_state in {"locked", "failed"}:
                    needs_decode = False
                elif obj.get("partial") and not obj.get("read_edge_label"):
                    # Skip clipped arrivals, except when the line camera can check the HD label.
                    needs_decode = False
                else:
                    needs_decode = rec.decode_attempts < req_attempts and rec.confirm_count < req_confirm

                matched.append((obj, rec, needs_decode))
            return matched

    def commit_decode(
        self,
        rec: _TrackRecord,
        parcel: dict[str, Any],
        resolved: dict[str, Any] | None,
        *,
        now: float,
        confirm_reads: int | None = None,
        max_attempts: int | None = None,
    ) -> None:
        """Apply one bounded decode attempt onto a scanning track and lock once confirmed/exhausted."""
        req_confirm = max(1, self.confirm_reads if confirm_reads is None else confirm_reads)
        req_attempts = max(req_confirm, self.max_attempts if max_attempts is None else max_attempts)

        with self._lock:
            if rec.binding_state != "scanning" or resolved is None:
                return
            if rec.last_decode is not None and now <= rec.last_decode:
                return
            rec.last_decode = now
            rec.decode_attempts += 1
            if resolved.get("zone_reason") == "CONFLICT_CODES":
                rec.binding_state, rec.zone, rec.zone_reason = "failed", "ERROR", "CONFLICT_CODES"
                rec.tracking_code, rec.codes, rec.shipment = None, [], {}
                return

            if resolved.get("code_bound"):
                primary_payload = resolved["codes"][0]["payload"] if resolved.get("codes") else None
                sig = (resolved["zone"], resolved.get("tracking_code"), primary_payload)
                if rec.votes and sig not in rec.votes:
                    rec.binding_state, rec.zone, rec.zone_reason = "failed", "ERROR", "CONFLICT_CODES"
                    rec.tracking_code, rec.codes, rec.shipment = None, [], {}
                    return
                rec.votes[sig] = rec.votes.get(sig, 0) + 1
                votes_now = rec.votes[sig]
                if votes_now >= rec.confirm_count:
                    rec.confirm_count = votes_now
                    rec.zone = resolved["zone"]
                    rec.zone_reason = resolved["zone_reason"]
                    rec.tracking_code = resolved.get("tracking_code")
                    rec.shipment = dict(resolved.get("shipment") or {})
                    rec.codes = list(resolved.get("codes") or [])
                    rec.code_rel_offsets = _relative_code_offsets(rec.codes, parcel["center_px"])
                    rec.bound_at = now
                if votes_now >= req_confirm:
                    rec.binding_state = "locked"
            if rec.binding_state == "scanning" and rec.decode_attempts >= req_attempts:
                rec.binding_state = "failed"
                rec.zone = "ERROR"
                rec.zone_reason = "UNCONFIRMED" if rec.confirm_count else resolved.get("zone_reason", "UNREADABLE")
                rec.tracking_code, rec.codes, rec.shipment = None, [], {}

    def materialize(
        self,
        parcel: dict[str, Any],
        rec: _TrackRecord,
        live_boxes: list[dict[str, Any]],
        *,
        decoded_this_frame: bool,
        frame_size: tuple[int, int],
        confirm_reads: int | None = None,
        max_attempts: int | None = None,
    ) -> dict[str, Any]:
        """Build the API dict for one tracked parcel with its locked/scanning state & live QR boxes."""
        req_confirm = max(1, self.confirm_reads if confirm_reads is None else confirm_reads)
        req_attempts = max(req_confirm, self.max_attempts if max_attempts is None else max_attempts)

        with self._lock:
            display_boxes = list(live_boxes)
            if not display_boxes and rec.code_rel_offsets and rec.binding_state == "locked":
                display_boxes = _project_relative_code_boxes(
                    rec.code_rel_offsets, parcel["center_px"], frame_size
                )

            if rec.binding_state == "locked":
                binding_source = "locked"
            elif rec.binding_state == "failed":
                binding_source = "failed"
            elif rec.binding_state == "damaged":
                binding_source = "damaged"
            elif decoded_this_frame and rec.confirm_count > 0:
                binding_source = "scanning_matched"
            else:
                binding_source = "scanning"

            return {
                **parcel,
                "track_id": rec.track_id,
                "stable_frames": rec.seen_frames,
                "binding_state": rec.binding_state,
                "binding_source": binding_source,
                "decoded_this_frame": decoded_this_frame,
                "decode_attempts": rec.decode_attempts,
                "max_attempts": req_attempts,
                "confirm_count": rec.confirm_count,
                "confirm_reads": req_confirm,
                "zone": rec.zone,
                "zone_reason": rec.zone_reason,
                "tracking_code": rec.tracking_code,
                "shipment": dict(rec.shipment),
                "codes": list(rec.codes),
                "live_code_boxes": display_boxes,
                "code_bound": rec.binding_state == "locked",
                "bound_at": rec.bound_at,
            }

    def update(self, objects: list[dict[str, Any]], now: float | None = None) -> list[dict[str, Any]]:
        """Convenience direct-update API (used by unit tests & external callers)."""
        ts = time.time() if now is None else now
        matched = self.associate(objects, now=ts)
        output: list[dict[str, Any]] = []
        for obj, rec, needs_decode in matched:
            if needs_decode:
                self.commit_decode(rec, obj, obj, now=ts)
            output.append(
                self.materialize(
                    obj,
                    rec,
                    live_boxes=[],
                    decoded_this_frame=needs_decode,
                    frame_size=(640, 480),
                )
            )
        output.sort(key=lambda item: (item["track_id"], item["center_px"][0]))
        return output


def _assign_live_code_boxes(
    live_boxes: list[dict[str, Any]], parcels: list[dict[str, Any]]
) -> tuple[list[list[dict[str, Any]]], list[dict[str, Any]]]:
    per_parcel: list[list[dict[str, Any]]] = [[] for _ in parcels]
    unmatched_boxes: list[dict[str, Any]] = []
    for box in live_boxes:
        best_idx = -1
        best_score = 0.0
        for idx, parcel in enumerate(parcels):
            score = _code_containment_score(box["bbox"], parcel)
            if score > best_score:
                best_score = score
                best_idx = idx
        if best_idx >= 0 and best_score >= 0.40:
            per_parcel[best_idx].append(box)
        else:
            unmatched_boxes.append(box)
    return per_parcel, unmatched_boxes


def _visible_parcel(image: np.ndarray, parcel: dict[str, Any]) -> bool:
    confidence = parcel.get("confidence", 1)
    if belt_glare(image, parcel["bbox"], weak_detection=confidence < .80):
        return False
    if confidence < .60 and not parcel.get("partial") and parcel.get("obb"):
        # A single narrow finger of the gripper can trigger the parcel detector.
        sides = np.linalg.norm(np.diff(np.float32(parcel["obb"]), axis=0), axis=1)
        if sides.min() < .40 * sides.max():
            return False
    if confidence < .80:
        # The lamp at the rail has a dark rim but no print in its bright core.
        x, y, r, b = parcel["bbox"]
        dx, dy = (r-x)//5, (b-y)//5
        core = image[y+dy:b-dy, x+dx:r-dx]
        if core.size and (core.min(axis=2) > 235).mean() > .42 and (core.max(axis=2) < 85).mean() < .01:
            return False
    return True


def line_overlay(image: np.ndarray) -> dict[str, Any]:
    """Current geometry only. Never vote, count a lifted parcel or change a pick target."""
    h, w = image.shape[:2]
    parcels = [p for p in _detect_parcels(image, detector="yolo") if _visible_parcel(image, p)]
    if not parcels:
        belt = detect_belt_geometry(image)
        found = BoxLine._locate_belt_opencv(image, belt) if belt["visible"] else None
        if found:
            points = np.rint(found["raw"]).astype(np.int32)
            points = np.clip(points, (0, 0), (w - 1, h - 1))
            parcels.append(dict(obb=points.tolist(), detector="opencv_belt",
                                bbox=[*points.min(0).tolist(), *points.max(0).tolist()]))

    # Small metal fasteners on the gripper resemble QR finder patterns.
    boxes = [b for b in _detect_live_code_boxes(image)
             if (b["class"] == "qr_code" or b.get("confidence", 0) >= .60)
             and cv2.contourArea(np.float32(b["bbox"])) >= .003 * w * h]
    if not boxes:
        # Geometry can still be recovered without a model or a decodable payload.
        ok, quads = cv2.QRCodeDetector().detectMulti(image)
        if ok:
            boxes = [{"bbox": np.rint(q).astype(int).tolist(), "source": "finder", "class": "qr_code"}
                     for q in quads if np.isfinite(q).all() and cv2.isContourConvex(q)]
    assigned, unmatched = _assign_live_code_boxes(boxes, parcels)
    objects = [dict(obb=p.get("obb"), bbox=p["bbox"], partial=p.get("partial", False),
                    candidate=p.get("detector") == "opencv_belt" or p.get("confidence", 1) < .60,
                    live_code_boxes=local) for p, local in zip(parcels, assigned)]
    return dict(status="ready", frame_size=[w, h], objects=objects, unmatched_live_boxes=unmatched)


def analyze_detach_frame(
    image: np.ndarray,
    *,
    belt_vision: BeltVision | None = None,
    pick_setup: PickSetup | None = None,
    detector: str = "hybrid",
    tracker: ParcelTracker | None = None,
    rescue_crop: bool = True,
    detail: bytes | None = None,
    min_confidence: float = 0.,
    line_scan: bool = False,
    frame_time: float | None = None,
    confirm_reads: int | None = None,
    max_attempts: int | None = None,
) -> dict[str, Any]:
    """Detect parcels, track live QR/barcode boxes, and run bounded decode only until locked."""
    h, w = image.shape[:2]
    now = time.time() if frame_time is None else frame_time
    t0 = time.perf_counter()

    parcels = _detect_parcels(
        image,
        belt_vision=belt_vision,
        pick_setup=pick_setup,
        detector=detector,
    )
    parcels = [p for p in parcels if p.get("confidence", 1.) >= min_confidence]
    if line_scan:
        parcels = [p for p in parcels if not belt_glare(image, p["bbox"], weak_detection=p.get("confidence", 1) < .80)]
        for parcel in parcels:
            if parcel.get("partial") and detail and parcel["bbox"][1] <= 6:
                parcel["read_edge_label"] = True
    # Lightweight box-only QR/barcode detection so live QR overlay stays active even after locking!
    live_boxes = [] if line_scan else _detect_live_code_boxes(image)
    per_parcel_live_boxes, unmatched_live_boxes = _assign_live_code_boxes(live_boxes, parcels)
    t1 = time.perf_counter()

    unmatched_codes: list[dict[str, Any]] = []
    decoded_count = 0

    if tracker is not None:
        matched = tracker.associate(
            parcels,
            now=now,
            confirm_reads=confirm_reads,
            max_attempts=max_attempts,
        )
        bound_objects: list[dict[str, Any]] = []
        for idx, (parcel, rec, needs_decode) in enumerate(matched):
            if needs_decode:
                decoded_count += 1
                roi_codes = _decode_parcel_roi(image, parcel, detail) if detail else _decode_parcel_roi(image, parcel)
                resolved = _resolve_parcel_binding(parcel, roi_codes)
                tracker.commit_decode(
                    rec,
                    parcel,
                    resolved,
                    now=now,
                    confirm_reads=confirm_reads,
                    max_attempts=max_attempts,
                )
            item = tracker.materialize(
                parcel,
                rec,
                live_boxes=per_parcel_live_boxes[idx],
                decoded_this_frame=needs_decode,
                frame_size=(w, h),
                confirm_reads=confirm_reads,
                max_attempts=max_attempts,
            )
            bound_objects.append(item)
        bound_objects.sort(key=lambda item: (item["track_id"], item["center_px"][0]))
    else:
        # Stateless mode: full-frame decode + optional per-parcel crop rescue.
        full_codes = _dedupe_codes(decode_image_codes(image))
        decoded_count = len(parcels)
        per_parcel_codes: list[list[tuple[DecodedParcel, float]]] = [[] for _ in parcels]
        for code in full_codes:
            best_idx = -1
            best_score = 0.0
            for idx, parcel in enumerate(parcels):
                score = _code_containment_score(code.bbox, parcel)
                if score > best_score:
                    best_score = score
                    best_idx = idx
            if best_idx >= 0 and best_score >= 0.40:
                per_parcel_codes[best_idx].append((code, best_score))
            else:
                unmatched_codes.append(_serialize_code(code))

        if rescue_crop and parcels:
            for idx, parcel in enumerate(parcels):
                if per_parcel_codes[idx] or parcel.get("partial"):
                    continue
                per_parcel_codes[idx].extend(_decode_parcel_roi(image, parcel))

        bound_objects = []
        for idx, parcel in enumerate(parcels):
            resolved = _resolve_parcel_binding(parcel, per_parcel_codes[idx])
            resolved["track_id"] = idx + 1
            resolved["stable_frames"] = 1
            resolved["binding_state"] = (
                "damaged" if resolved["damaged"] else ("locked" if resolved["code_bound"] else "scanning")
            )
            resolved["decoded_this_frame"] = True
            resolved["decode_attempts"] = 1
            resolved["max_attempts"] = 1
            resolved["confirm_count"] = 1 if resolved["code_bound"] else 0
            resolved["confirm_reads"] = 1
            boxes = list(per_parcel_live_boxes[idx])
            if not boxes:
                boxes = [
                    {
                        "class": "qr_code" if c.get("type") == "QR" else "barcode",
                        "bbox": c["bbox"],
                        "confidence": None,
                        "source": "decoded",
                    }
                    for c in resolved["codes"]
                    if c.get("bbox")
                ]
            resolved["live_code_boxes"] = boxes
            bound_objects.append(resolved)

    t2 = time.perf_counter()

    zone_counts = {z: 0 for z in ZONES}
    bound_count = 0
    locked_count = 0
    scanning_count = 0
    damaged_count = 0
    for obj in bound_objects:
        z = obj.get("zone", "ERROR")
        if z in zone_counts:
            zone_counts[z] += 1
        if obj.get("code_bound"):
            bound_count += 1
        if obj.get("binding_state") == "locked":
            locked_count += 1
        elif obj.get("binding_state") == "scanning":
            scanning_count += 1
        if obj.get("damaged"):
            damaged_count += 1

    return {
        "status": "ready",
        "frame_size": [w, h],
        "detector": detector,
        "parcel_obb_ready": ParcelOBBLocator.default().available,
        "objects": bound_objects,
        "unmatched_codes": unmatched_codes,
        "unmatched_live_boxes": unmatched_live_boxes,
        "summary": {
            "total": len(bound_objects),
            "bound": bound_count,
            "locked": locked_count,
            "scanning": scanning_count,
            "unbound": len(bound_objects) - bound_count,
            "damaged": damaged_count,
            "decoded_this_frame": decoded_count,
            "zones": zone_counts,
        },
        "timing_ms": {
            "detect_ms": round((t1 - t0) * 1000.0, 1),
            "decode_ms": round((t2 - t1) * 1000.0, 1),
            "total_ms": round((t2 - t0) * 1000.0, 1),
        },
    }
