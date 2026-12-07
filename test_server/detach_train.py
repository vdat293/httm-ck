"""Manage real empty-belt and parcel capture datasets collected from /detach-train."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

DEFAULT_CAPTURE_DIR = Path(__file__).resolve().parent.parent / "ai_training" / "real_captures"
VALID_CATEGORIES = ("empty", "object")
VALID_SUBCATEGORIES = ("normal", "multi", "damaged", "hard_light", "rotated")


class RealCaptureStore:
    """Thread-safe on-disk store for real empty-belt and object training captures."""

    def __init__(self, root: Path = DEFAULT_CAPTURE_DIR) -> None:
        self.root = root
        self._lock = threading.Lock()

    @property
    def manifest_path(self) -> Path:
        return self.root / "manifest.json"

    def _ensure_dirs(self) -> None:
        (self.root / "empty").mkdir(parents=True, exist_ok=True)
        (self.root / "objects").mkdir(parents=True, exist_ok=True)

    def _read_manifest_unlocked(self) -> list[dict[str, Any]]:
        if not self.manifest_path.exists():
            return []
        try:
            data = json.loads(self.manifest_path.read_bytes())
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def _write_manifest_unlocked(self, items: list[dict[str, Any]]) -> None:
        self._ensure_dirs()
        tmp = tempfile.NamedTemporaryFile(dir=self.root, delete=False)
        tmp_path = Path(tmp.name)
        try:
            with tmp:
                tmp.write(json.dumps(items, ensure_ascii=False, indent=2).encode("utf-8"))
            tmp_path.replace(self.manifest_path)
        finally:
            tmp_path.unlink(missing_ok=True)

    @staticmethod
    def _camera_tag(slot: int, camera_uid: str) -> str:
        if "4a545233" in camera_uid:
            return "cam1"
        if "1bcf0d1a" in camera_uid:
            return "cam2"
        return f"cam{slot + 1}"

    def save(
        self,
        *,
        jpeg: bytes,
        frame_size: tuple[int, int],
        slot: int,
        camera_uid: str,
        category: str,
        subcategory: str = "normal",
        note: str = "",
    ) -> dict[str, Any]:
        if category not in VALID_CATEGORIES:
            raise ValueError("Phân loại ảnh phải là 'empty' hoặc 'object'.")
        if subcategory not in VALID_SUBCATEGORIES:
            subcategory = "normal"

        now = time.time()
        stamp = datetime.fromtimestamp(now).strftime("%Y%m%d_%H%M%S_%f")[:-3]
        cam_tag = self._camera_tag(slot, camera_uid)
        short = uuid.uuid4().hex[:6]
        folder = "empty" if category == "empty" else "objects"
        item_id = f"{cam_tag}_{category}_{stamp}_{short}"
        rel_path = f"{folder}/{item_id}.jpg"

        with self._lock:
            self._ensure_dirs()
            (self.root / rel_path).write_bytes(jpeg)
            record: dict[str, Any] = {
                "id": item_id,
                "category": category,
                "subcategory": "normal" if category == "empty" else subcategory,
                "slot": slot,
                "camera_uid": camera_uid,
                "camera_tag": cam_tag,
                "frame_size": [int(frame_size[0]), int(frame_size[1])],
                "size_bytes": len(jpeg),
                "captured_at": now,
                "captured_iso": datetime.fromtimestamp(now).isoformat(timespec="seconds"),
                "note": note.strip()[:200],
                "rel_path": rel_path,
            }
            items = self._read_manifest_unlocked()
            items.append(record)
            self._write_manifest_unlocked(items)
            return record

    def _counts(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        by_cam: dict[str, dict[str, int]] = {}
        total_empty = 0
        total_object = 0
        for item in items:
            cat = item.get("category")
            tag = item.get("camera_tag") or f"cam{int(item.get('slot', 0)) + 1}"
            bucket = by_cam.setdefault(tag, {"empty": 0, "object": 0, "total": 0})
            if cat == "empty":
                total_empty += 1
                bucket["empty"] += 1
            else:
                total_object += 1
                bucket["object"] += 1
            bucket["total"] += 1
        return {
            "total": len(items),
            "empty": total_empty,
            "object": total_object,
            "by_camera": by_cam,
        }

    def list_items(
        self,
        *,
        category: str | None = None,
        camera_tag: str | None = None,
        limit: int = 300,
    ) -> dict[str, Any]:
        with self._lock:
            all_items = self._read_manifest_unlocked()
            # Keep only entries whose files still exist on disk.
            existing = [item for item in all_items if (self.root / item["rel_path"]).exists()]
            if len(existing) != len(all_items):
                self._write_manifest_unlocked(existing)
            counts = self._counts(existing)

        filtered = existing
        if category in VALID_CATEGORIES:
            filtered = [item for item in filtered if item.get("category") == category]
        if camera_tag:
            filtered = [item for item in filtered if item.get("camera_tag") == camera_tag]

        # Return newest first for fast review.
        newest_first = list(reversed(filtered))[: max(1, min(1000, limit))]
        return {
            "storage_dir": str(self.root),
            "counts": counts,
            "items": newest_first,
        }

    def read_image(self, item_id: str) -> bytes | None:
        if "/" in item_id or "\\" in item_id or ".." in item_id:
            return None
        with self._lock:
            items = self._read_manifest_unlocked()
            match = next((item for item in items if item.get("id") == item_id), None)
        if match is None:
            return None
        path = self.root / match["rel_path"]
        return path.read_bytes() if path.exists() else None

    def delete_item(self, item_id: str) -> bool:
        with self._lock:
            items = self._read_manifest_unlocked()
            kept: list[dict[str, Any]] = []
            removed: dict[str, Any] | None = None
            for item in items:
                if item.get("id") == item_id and removed is None:
                    removed = item
                else:
                    kept.append(item)
            if removed is None:
                return False
            (self.root / removed["rel_path"]).unlink(missing_ok=True)
            self._write_manifest_unlocked(kept)
            return True

    def clear(self, *, category: str | None = None, camera_tag: str | None = None) -> int:
        with self._lock:
            items = self._read_manifest_unlocked()
            kept: list[dict[str, Any]] = []
            removed_count = 0
            for item in items:
                match_cat = category is None or item.get("category") == category
                match_cam = camera_tag is None or item.get("camera_tag") == camera_tag
                if match_cat and match_cam:
                    (self.root / item["rel_path"]).unlink(missing_ok=True)
                    removed_count += 1
                else:
                    kept.append(item)
            if removed_count:
                self._write_manifest_unlocked(kept)
            return removed_count
