import struct
import sys
import time

import numpy as np

from test_server import server, windows_camera


def test_windows_camera_falls_back_to_msmf_and_releases_probes(monkeypatch):
    probes = []

    class Capture:
        def __init__(self, index, backend):
            self.opened = (index, backend) == (1, windows_camera.BACKENDS["MSMF"])
            self.released = False
            probes.append(self)

        def isOpened(self):
            return self.opened

        def release(self):
            self.released = True

    monkeypatch.setattr(windows_camera, "MAX_CAMERAS", 3)
    monkeypatch.setattr(windows_camera.cv2, "VideoCapture", Capture)
    assert [camera["uid"] for camera in windows_camera.list_cameras()] == ["opencv:MSMF:1"]
    assert len(probes) == 6
    assert all(probe.released for probe in probes)


def test_windows_worker_emits_capture_timestamp_and_disconnect(monkeypatch):
    frame = np.full((48, 64, 3), 80, np.uint8)

    class Capture:
        reads = 0
        released = False

        def isOpened(self):
            return True

        def set(self, *_args):
            return True

        def read(self):
            self.reads += 1
            return (True, frame) if self.reads == 1 else (False, None)

        def release(self):
            self.released = True

    capture = Capture()
    packets = []
    monkeypatch.setattr(windows_camera.cv2, "VideoCapture", lambda *_: capture)
    monkeypatch.setattr(windows_camera.time, "sleep", lambda _: None)
    before = time.time()
    windows_camera.stream_camera(1, "opencv:DSHOW:0", 30, lambda *packet: packets.append(packet))

    assert [channel for channel, _ in packets] == [1, 3]
    data = packets[0][1]
    assert before <= struct.unpack_from(">d", data)[0] <= time.time()
    assert np.allclose(server.decode_jpeg(data[8:]), frame)
    assert capture.released


def test_camera_manager_uses_capture_time_and_resets_on_stop(monkeypatch):
    captured_at = time.time() - 0.2
    jpeg = b"example jpeg"
    message = b"Camera is unplugged"
    frame = struct.pack(">BId", 0, len(jpeg) + 8, captured_at) + jpeg
    error = struct.pack(">BI", 3, len(message)) + message
    script = f"import sys; sys.stdout.buffer.write({(error + frame)!r}); sys.stdout.flush()"
    monkeypatch.setattr(server.sys, "platform", "win32")
    monkeypatch.setattr(server, "camera_helper_command", lambda *_: [sys.executable, "-c", script])
    camera = server.DualCameraManager()
    try:
        camera.start(uid0="opencv:DSHOW:0", uid1="opencv:DSHOW:1", parallel=True)
        with camera._conds[0]:
            assert camera._conds[0].wait_for(lambda: camera.frame_counts[0] == 1, timeout=5)
        assert camera.latest_frame(0) == (jpeg, captured_at)
        assert camera.status_dict()["1"]["error"] == message.decode()
        camera.start(uid0="", uid1="")
        assert camera.latest_frame(0) == (None, 0)
    finally:
        camera.stop()
