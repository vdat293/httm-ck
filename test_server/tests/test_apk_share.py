import hashlib
import http.client
import threading
import time
import zipfile
from http.server import ThreadingHTTPServer

import cv2
import numpy as np
import pytest

from test_server import apk_share as share


def test_release_requires_matching_file_and_ca(tmp_path):
    path = tmp_path / share.APK
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("res/RK.cer", b"test-ca")
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    path.with_suffix(".apk.sha256").write_text(f"{digest}  {share.APK}\n", "ascii")
    assert share.read_release(tmp_path, b"test-ca") == (data, digest)
    with pytest.raises(ValueError, match="CA"):
        share.read_release(tmp_path, b"other")
    path.write_bytes(data + b"modified")
    with pytest.raises(ValueError, match="SHA-256"):
        share.read_release(tmp_path, b"test-ca")


def test_separate_download_and_station_codes():
    first = "http://192.168.1.152:8100/4m6gx9HzO50_c55dYIepFlQE/"
    second = "https://192.168.1.152:8099/mobile/"
    phone, desk, qr1, qr2 = share.pages(first, second, 123, "0" * 64, "15:25")
    for png, url in ((qr1, first), (qr2, second)):
        image = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_GRAYSCALE)
        assert cv2.QRCodeDetector().detectAndDecode(image)[0] == url
        assert url in desk
    assert f'href="{share.APK}"' in phone.decode()
    assert share.private_ip("192.168.1.152")
    assert not share.private_ip("203.0.113.1")
    assert not share.private_ip("169.254.1.1")


def test_limited_routes_and_expiry():
    # Run the same handler on loopback without opening the LAN listener.
    with ThreadingHTTPServer(("127.0.0.1", 0), share.Installer) as server:
        server.routes = {"/test/" + share.APK: ("application/vnd.android.package-archive", b"apk")}
        server.deadline = time.monotonic() + 60
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        def get(path):
            client = http.client.HTTPConnection(*server.server_address, timeout=3)
            try:
                client.request("GET", path)
                response = client.getresponse()
                return response.status, response.read()
            finally:
                client.close()
        try:
            assert get("/test/" + share.APK) == (200, b"apk")
            for path in ("/", "/mobile/login", "/test/../station.key", "/test/TramPhanLoai-debug.apk"):
                assert get(path)[0] == 404
            server.deadline = time.monotonic()
            assert get("/test/" + share.APK)[0] == 404
        finally:
            server.shutdown()
            thread.join()
