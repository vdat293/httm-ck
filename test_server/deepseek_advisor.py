"""Read-only fusion of local camera diagnostics and DeepSeek recommendations."""
import asyncio
import json
import os
import time
from collections import deque
from pathlib import Path
from typing import Literal

import cv2
import httpx
import numpy as np
from pydantic import BaseModel, ConfigDict

from test_server.box_line import conveyor_spec, detect_belt_geometry
from test_server.view_alignment import check_view, rail_matches, same_camera_model

KEY_FILE = Path.home() / ".config" / "httm-ck" / "deepseek.key"
MODEL = "deepseek-flash"
ENDPOINT = "https://api.deepseek.com/chat/completions"
ACTIONS = {
    "restore_view": "Đối chiếu các mốc cố định với ảnh chuẩn rồi căn lại camera chính.",
    "clear_view": "Kiểm tra ánh sáng và vật che con lăn trái hoặc thanh dưới.",
    "check_camera": "Kiểm tra nguồn hình, tiêu cự và độ phân giải của camera.",
    "check_teaching": "Đối chiếu ảnh mẫu, loại vật và vùng đã dạy trước khi thử gắp.",
    "contrast": "Đọc lại QR với tương phản cục bộ.",
    "red_channel": "Đọc lại QR bằng kênh đỏ để giảm lóa.",
    "verify": "Đo lại trên khung hình mới và kiểm tra điều kiện Auto.",
}


def api_key():
    value = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if not value:
        try:
            value = KEY_FILE.read_text().strip()
        except (OSError, UnicodeError):
            return ""
    return value if value.isascii() and value.isprintable() and " " not in value else ""


class Advice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    action: Literal["restore_view", "clear_view", "check_camera", "check_teaching", "verify", "contrast", "red_channel"]
    reason: str


def measure(ref, uid, frame, other):
    """Measure conveyor belt geometry (all corners/edges) and fixed-hardware offsets."""
    def quality(im):
        if im is None:
            return "missing"
        return "dark" if np.percentile(im[::8, ::8], 95) < 20 else "live"

    conveyor = detect_belt_geometry(frame) if frame is not None else {"visible": False, "green_ratio": 0.0, "hull_ratio": 0.0}
    data = dict(
        primary=quality(frame), secondary=quality(other), anchors=[], aligned=False,
        belt_visible=bool(conveyor.get("visible")), conveyor=conveyor,
        ir_grasp_profile=conveyor_spec(),
    )
    if data["primary"] != "live":
        return data, "check_camera", "Camera chính thiếu ảnh mới hoặc ảnh quá tối."
    if ref is None:
        if data["belt_visible"]:
            return data, "verify", f"{conveyor['message']} Băng dừng bằng IR nên góc gắp luôn chính xác."
        return data, "check_teaching", "Chưa có ảnh chuẩn của bộ mẫu."
    if not same_camera_model(uid, ref["camera"]) or frame.shape[1::-1] != (ref["width"], ref["height"]):
        if data["belt_visible"]:
            return data, "verify", f"{conveyor['message']} Camera khác khung chuẩn cũ nhưng thấy rõ băng chuyền và dừng bằng IR — sẵn sàng gắp Auto."
        return data, "check_camera", "Camera hoặc độ phân giải khác bộ mẫu."
    view = check_view(ref, uid, frame)
    if view["state"] == "ok":
        data.update(aligned=True, drift_px=view["drift"], residual_px=view["error"],
                    camera_view_mode="reference_aligned")
        return data, "verify", view["message"]
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    original = cv2.imdecode(np.frombuffer(ref["jpeg"], np.uint8), cv2.IMREAD_GRAYSCALE)
    if original is None:
        if data["belt_visible"]:
            data["camera_view_mode"] = "belt_only_flexible"
            return data, "verify", f"{conveyor['message']} Băng dừng bằng IR nên góc gắp luôn chính xác."
        return data, "check_teaching", view["message"]
    data["reference_px"] = json.loads(ref["marks"])[:4]
    for mark in data["reference_px"]:
        try:
            xy = rail_matches(original, gray, [mark], 89)[0]
            data["anchors"].append(np.round(xy - mark, 1).tolist())
        except (cv2.error, ValueError):
            data["anchors"].append(None)
    offsets = [pair for pair in data["anchors"] if pair is not None]
    if len(offsets) >= 3:
        dx, dy = np.median(offsets, axis=0)
        data["median_px"] = [round(float(dx), 1), round(float(dy), 1)]
        spread = np.ptp(offsets, axis=0)
        data["spread_px"] = np.round(spread, 1).tolist()
    if data["belt_visible"]:
        data["camera_view_mode"] = "belt_only_flexible"
        c = conveyor
        return (
            data, "verify",
            f"Đã nhận đủ 4 góc & cạnh băng chuyền ({c['size_px'][0]:.0f}×{c['size_px'][1]:.0f} px, "
            f"góc {c['angle_deg']:+.1f}°). Vật dừng bằng cảm biến IR nên góc gắp luôn chính xác — sẵn sàng Auto.",
        )
    data["camera_view_mode"] = "belt_not_visible"
    if len(offsets) < 3:
        return data, "clear_view", view["message"]
    dx, dy = data["median_px"]
    spread = data["spread_px"]
    notes = []
    if abs(dx) >= 2:
        notes.append(f"{abs(dx):.0f} px sang {'phải' if dx > 0 else 'trái'}")
    if abs(dy) >= 2:
        notes.append(f"{abs(dy):.0f} px {'xuống' if dy > 0 else 'lên'}")
    message = "Mốc trên ảnh lệch " + ", ".join(notes) + "." if notes else view["message"]
    if max(spread) > 8:
        message += " Các mốc lệch không đều. Kiểm tra góc nghiêng và độ cao camera."
    return data, "restore_view", message


def box_context(points, match=None):
    """Allowlist only numeric measurements of verified box lifts (all samples), never shipment metadata."""
    def numbers(values, length, limit):
        return (isinstance(values, (list, tuple)) and len(values) == length and
                all(type(v) in (int, float) and 0 <= v <= limit for v in values))

    samples = []
    for point in points:
        trial = point.get("trial") or {}
        if (trial.get("source") != "manual_box" or trial.get("lift_observed") is not True
                or not numbers(point.get("pose"), 6, 180)
                or not numbers(trial.get("lift_pose"), 6, 180)
                or not numbers(point.get("center_px"), 2, 640)):
            continue
        sample = dict(center_px=point["center_px"], grasp_deg=point["pose"],
                      lift_deg=trial["lift_pose"], lift_observed=True,
                      arrival_verified=trial.get("arrival_verified") is True)
        if trial.get("coordinate_space"):
            sample["coordinate_space"] = trial["coordinate_space"]
        if trial.get("fx") is not None and trial.get("fy") is not None:
            sample["fx"] = round(float(trial["fx"]), 4)
            sample["fy"] = round(float(trial["fy"]), 4)
        if numbers(trial.get("mid_pose"), 6, 180):
            sample["mid_deg"] = list(trial["mid_pose"])
        if numbers(trial.get("waypoint_pose"), 6, 180):
            sample["waypoint_deg"] = list(trial["waypoint_pose"])
        if trial.get("open_angle") is not None:
            sample["open_deg"] = int(trial["open_angle"])
        if match and match.get("sample") == point["id"]:
            sample["current_offset_px"] = match["offset"]
        samples.append(sample)
    samples.sort(key=lambda s: (s.get("current_offset_px", float("inf")), 0 if s.get("fx") is not None else 1))
    return samples


async def consult(data, key):
    instruction = (
        "Phân tích thị giác và nội suy 2D cho tay máy phân loại hộp trên băng chuyền bằng tiếng Việt. "
        "Cảm biến IR chỉ xác nhận vật dừng trên băng, KHÔNG bảo đảm tự động đúng góc gắp cho mọi vị trí. "
        "Bộ não nội suy 2D theo (fx, fy) trên mặt băng chuyền xanh (barycentric trong tam giác mẫu đã dạy hoặc đoạn nối trong bán kính an toàn) "
        "từ các mẫu Hộp IR trong box_lifts có coordinate_space='raw_belt' (gồm fx, fy, grasp_deg, lift_deg, mid_deg, waypoint_deg). "
        "Mẫu cũ không có fx/fy dùng cho ảnh chuẩn; mẫu trụ (Mặc định, mở 63°) không trộn vào hộp (mở 55°). "
        "Trường conveyor chứa 4 góc (corners_px), 4 cạnh (edges_px), kích thước (size_px), góc nghiêng (angle_deg) và green_ratio. "
        "Khi issue là difficult_angle: kiểm tra trường auto_continuing. Nếu auto_continuing là true, hệ thống VẪN ĐANG CHẠY AUTO bằng nội suy mở rộng tại máy "
        "và chỉ nhờ bạn ghi chú ngắn điểm (fx, fy) nên dạy bổ sung sau (KHÔNG nói 'đã dừng' hay 'trước khi bật Auto'). "
        "Nếu auto_continuing là false, hệ thống đã dừng an toàn trước khi hạ tay. Hãy giải thích ngắn dựa trên (fx, fy), reasons và nearest_samples (chọn check_teaching). "
        "Khi issue là qr: chọn contrast hoặc red_channel (nếu vẫn không đọc được, hệ thống nâng đọc ở [76,34,28,150,90] rồi chuyển khay ERR [50,150,95,135,90]). "
        "Khi belt_visible là false: xem anchors và chọn restore_view, clear_view hoặc check_camera. "
        "Chỉ chẩn đoán — tuyệt đối không tự sinh góc servo hay ra lệnh chạy tay máy. "
        "Ưu tiên action trong local_action. Trả JSON gồm action và reason (tối đa 240 ký tự). Chọn action trong " + ", ".join(ACTIONS) +
        '. Ví dụ {"action":"check_teaching","reason":"Hộp ở (fx=0.52, fy=0.38) nằm ngoài tam giác mẫu đã dạy; cần dạy thêm 1 mẫu góc gắp tại vùng này trước khi bật Auto."}'
    )
    body = dict(model=MODEL, thinking={"type":"disabled"}, max_tokens=350,
                response_format={"type":"json_object"},
                messages=[{"role":"system","content":instruction},
                          {"role":"user","content":json.dumps(data, allow_nan=False)}])
    async with httpx.AsyncClient(timeout=9, follow_redirects=False) as client:
        res = await client.post(ENDPOINT, headers={"Authorization":f"Bearer {key}"}, json=body)
        res.raise_for_status()
        choice = res.json()["choices"][0]
        if choice["finish_reason"] != "stop":
            raise ValueError("Incomplete response")
        answer = Advice.model_validate_json(choice["message"]["content"])
        if not 1 <= len(answer.reason) <= 240:
            raise ValueError("Invalid explanation")
        return answer


class Advisor:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.urgent_lock = asyncio.Lock()
        self.next_call = 0.
        self._urgent_events = deque(maxlen=40)

    async def analyze(self, data, local_action, message, *, min_interval: float = 30.0,
                      urgent: bool = False, event_id: str | None = None):
        result = dict(source="local", measurements=data, message=message,
                      action=local_action, recommendation=ACTIONS[local_action])
        key = api_key()
        if not key:
            return dict(result, note="Chưa cấu hình khóa DeepSeek. Đang dùng phân tích tại máy.")
        if urgent:
            if event_id and event_id in self._urgent_events:
                return dict(result, note="Sự kiện góc khó này đã được gửi DeepSeek phân tích.")
            async with self.urgent_lock:
                if event_id:
                    if event_id in self._urgent_events:
                        return dict(result, note="Sự kiện góc khó này đã được gửi DeepSeek phân tích.")
                    self._urgent_events.append(event_id)
                return await self._call_remote(data, local_action, result, key)
        if self.lock.locked() or time.monotonic() < self.next_call:
            return dict(result, note=f"Giới hạn một lần gọi DeepSeek mỗi {int(min_interval)} giây.")
        async with self.lock:
            self.next_call = time.monotonic() + min_interval
            return await self._call_remote(data, local_action, result, key)

    async def _call_remote(self, data, local_action, result, key):
        try:
            answer = await asyncio.wait_for(consult(data, key), 12)
        except httpx.HTTPStatusError as exc:
            return dict(result, note=f"DeepSeek trả HTTP {exc.response.status_code}. Đang dùng kết quả tại máy.")
        except (httpx.HTTPError, asyncio.TimeoutError, ValueError, KeyError, TypeError, IndexError):
            return dict(result, note="DeepSeek không phản hồi hoặc trả dữ liệu không hợp lệ.")
        # The model can refine diagnosis, never authorize a pick.
        allowed = {local_action}
        if data.get("issue") == "qr" and local_action == "contrast":
            allowed.add("red_channel")
        if local_action in ("clear_view", "restore_view"):
            allowed.update(("clear_view", "restore_view", "check_camera"))
        if answer.action not in allowed:
            return dict(result, note="Đề xuất không khớp với kiểm tra tại máy.")
        return dict(result, source="deepseek", reason=answer.reason,
                    action=answer.action, recommendation=ACTIONS[answer.action])
