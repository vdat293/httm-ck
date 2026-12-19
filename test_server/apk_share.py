"""Temporary LAN installer. Never expose a directory, station credentials or control APIs."""
import argparse
import base64
import hashlib
import http.client
import io
import json
import os
import secrets
import socket
import ssl
import time
import webbrowser
import zipfile
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from string import Template

import cv2

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "output"
APK = "TramPhanLoai-release.apk"
CA = ROOT / "backend/storage/mobile-private/station-ca.cer"
LAN = [IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
LIFETIME = 1800


def private_ip(host):
    return any(IPv4Address(host) in network for network in LAN)


def station_ip(port, ca, selected=None):
    candidates = [selected] if selected else socket.gethostbyname_ex(socket.gethostname())[2]
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cadata=ca)
    for host in candidates:
        if not private_ip(host):
            continue
        connection = http.client.HTTPSConnection(host, port, context=context, timeout=4)
        try:
            connection.request("GET", "/mobile/station", headers={"X-Station": "app"})
            response = connection.getresponse()
            if response.status == 200 and json.loads(response.read(1024)) == {"service": "httm-station", "version": 1}:
                return host
        except (OSError, http.client.HTTPException, ValueError):
            pass
        finally:
            connection.close()
    raise RuntimeError("Không xác minh được trạm. Kiểm tra chay_mobile.bat, IPv4 Wi-Fi và chứng chỉ.")


def read_release(folder, ca):
    data = (folder / APK).read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if (folder / (APK + ".sha256")).read_text("ascii").split() != [digest, APK]:
        raise ValueError("APK không khớp SHA-256. Hãy tạo lại bản Release.")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        # Release builds can shorten Android resource paths.
        certs = [f for f in archive.infolist() if f.filename.startswith("res/") and f.filename.endswith(".cer")]
        if len(certs) != 1 or certs[0].file_size != len(ca) or archive.read(certs[0]) != ca:
            raise ValueError("APK không chứa đúng CA của trạm. Hãy tạo lại bản Release.")
    return data, digest


def qr_png(url):
    matrix = cv2.QRCodeEncoder_create().encode(url)
    matrix = cv2.copyMakeBorder(matrix, 4, 4, 4, 4, cv2.BORDER_CONSTANT, value=255)
    image = cv2.resize(matrix, None, fx=10, fy=10, interpolation=cv2.INTER_NEAREST)
    return cv2.imencode(".png", image)[1].tobytes()


def encoded(data):
    return base64.b64encode(data).decode("ascii")


def pages(download, station, size, digest, expiry):
    template = Template(Path(__file__).with_suffix(".html").read_text("utf-8"))
    shared = dict(icon=encoded((ROOT / "mobile/public/icon-192.png").read_bytes()),
                  size=f"{size / 1_000_000:.2f}", digest=digest, expiry=expiry)
    phone = f"""<section><small>ANDROID · BẢN PHÁT HÀNH</small>
    <h2>Trạm phân loại</h2><p>Tải tệp APK và mở tệp trên điện thoại để cài đặt.</p>
    <a href="{APK}" download>Tải APK Android</a>
    <p>Sau khi cài, mở ứng dụng và quét mã thứ hai trên máy tính hoặc nhập địa chỉ sau.</p>
    <code>{station}</code><p>Không cần cài chứng chỉ CA vào điện thoại.</p></section>"""
    qr_download, qr_station = qr_png(download), qr_png(station)
    desk = f"""<section><small>01 · CAMERA ĐIỆN THOẠI</small><h2>Tải ứng dụng</h2>
    <img class="qr" src="data:image/png;base64,{encoded(qr_download)}" alt="QR tải Android">
    <p>Quét bằng camera điện thoại, chọn Tải APK Android rồi mở tệp để cài.</p>
    <code>{download}</code></section>
    <section><small>02 · TRONG ỨNG DỤNG</small><h2>Kết nối trạm</h2>
    <img class="qr" src="data:image/png;base64,{encoded(qr_station)}" alt="QR kết nối trạm">
    <p>Mở Trạm phân loại, chọn Quét mã QR của trạm. Kiểm tra địa chỉ rồi bấm Kết nối.</p>
    <code>{station}</code></section>"""
    return (template.substitute(**shared, mode="phone", title="Cài ứng dụng Android", cards=phone).encode(),
            template.substitute(**shared, mode="desk", title="Cài đặt và kết nối trạm", cards=desk),
            qr_download, qr_station)


class Installer(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Avoid recording the temporary URL.

    def do_GET(self):
        route = self.server.routes.get(self.path)
        if not route or time.monotonic() >= self.server.deadline:
            self.send_error(404)
            return
        content_type, data = route
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; img-src data:; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'")
        if self.path.endswith(".apk"):
            self.send_header("Content-Disposition", f'attachment; filename="{APK}"')
        self.end_headers()
        if self.command == "GET":
            self.wfile.write(data)

    do_HEAD = do_GET


class ShareServer(ThreadingHTTPServer):
    def verify_request(self, request, client_address):
        request.settimeout(15)
        return private_ip(client_address[0])


def share(host, port, station_port, data, digest, show):
    with ShareServer((host, port), Installer) as server:
        server.timeout = 1
        server.deadline = time.monotonic() + LIFETIME
        prefix = "/" + secrets.token_urlsafe(18) + "/"
        download = f"http://{host}:{port}{prefix}"
        station = f"https://{host}:{station_port}/mobile/"
        expiry = (datetime.now() + timedelta(seconds=LIFETIME)).strftime("%H:%M:%S %d/%m/%Y")
        phone, desk, first, second = pages(download, station, len(data), digest, expiry)
        server.routes = {prefix: ("text/html; charset=utf-8", phone),
                         prefix + APK: ("application/vnd.android.package-archive", data)}
        (OUT / "TramPhanLoai-QR-tai.png").write_bytes(first)
        (OUT / "TramPhanLoai-QR-ket-noi.png").write_bytes(second)
        sheet = OUT / "TramPhanLoai-QR.html"
        sheet.write_text(desk, "utf-8")
        print(f"Mở {sheet}\nHết hạn lúc {expiry}. Nhấn Ctrl+C để dừng chia sẻ.", flush=True)
        if show:
            webbrowser.open(sheet.as_uri())
        while time.monotonic() < server.deadline:
            server.handle_request()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--open", action="store_true")
    parser.add_argument("--ip", default=os.getenv("HTTM_SHARE_IP"))
    parser.add_argument("--port", type=int, default=int(os.getenv("HTTM_SHARE_PORT", "8100")))
    args = parser.parse_args()
    try:
        ca = CA.read_bytes()
        apk, checksum = read_release(OUT, ca)
        station_port = int(os.getenv("TEST_SERVER_PORT", "8099"))
        ip = station_ip(station_port, ca, args.ip)
        share(ip, args.port, station_port, apk, checksum, args.open)
    except KeyboardInterrupt:
        pass
    except (RuntimeError, ValueError, OSError, zipfile.BadZipFile) as error:
        raise SystemExit(f"Không chia sẻ được APK. {error}") from error
