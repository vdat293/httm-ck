"""Discover and stream OpenCV cameras for the Windows test console."""

from __future__ import annotations

import json
import struct
import sys
import threading
import time
from collections.abc import Callable

import cv2

BACKENDS = {"DSHOW": cv2.CAP_DSHOW, "MSMF": cv2.CAP_MSMF, "ANY": cv2.CAP_ANY}
MAX_CAMERAS = 8


def list_cameras() -> list[dict]:
    for name, backend in BACKENDS.items():
        cameras = []
        for index in range(MAX_CAMERAS):
            capture = cv2.VideoCapture(index, backend)
            try:
                if capture.isOpened():
                    cameras.append({
                        "uid": f"opencv:{name}:{index}",
                        "name": f"Camera {index}",
                        "model": name,
                    })
            finally:
                capture.release()
        if cameras:
            return cameras
    return []


def stream_camera(slot: int, uid: str, fps: int, emit: Callable[[int, bytes], None]) -> None:
    capture = None
    try:
        _, name, index = uid.split(":")
        capture = cv2.VideoCapture(int(index), BACKENDS[name])
        if not capture.isOpened():
            raise ValueError("Cannot open camera. Check the USB connection and other apps.")
        capture.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        capture.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
        capture.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
        capture.set(cv2.CAP_PROP_FPS, fps)
        failed_reads = 0
        next_frame_at = 0.0
        while True:
            readable, frame = capture.read()
            captured_at = time.time()
            if not readable or frame is None:
                failed_reads += 1
                if failed_reads == 5:
                    raise ValueError("Camera stopped sending frames. Check and select it again.")
                time.sleep(0.05)
                continue
            failed_reads = 0
            now = time.monotonic()
            if now < next_frame_at:
                continue
            next_frame_at = now + 1 / fps
            ok, encoded = cv2.imencode(".jpg", frame)
            if ok:
                emit(slot, struct.pack(">d", captured_at) + encoded.tobytes())
    except (KeyError, ValueError, cv2.error) as exc:
        emit(slot + 2, str(exc).encode("utf-8"))
    finally:
        if capture is not None:
            capture.release()


def stream_cameras(uids: list[str], parallel: bool) -> None:
    output = sys.stdout.buffer
    lock = threading.Lock()

    def emit(slot: int, payload: bytes) -> None:
        with lock:
            output.write(struct.pack(">BI", slot, len(payload)) + payload)
            output.flush()

    fps = 30 if parallel or not all(uids) else 10
    workers = [
        threading.Thread(target=stream_camera, args=(slot, uid, fps, emit))
        for slot, uid in enumerate(uids) if uid
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()


if __name__ == "__main__":
    if sys.argv[1:] == ["--list"]:
        print(json.dumps(list_cameras()))
    elif len(sys.argv) >= 4 and sys.argv[1] == "--dual":
        stream_cameras(sys.argv[2:4], "--parallel" in sys.argv[4:])
    else:
        sys.exit("Usage: windows_camera.py --list | --dual <uid0> <uid1> [--parallel]")
