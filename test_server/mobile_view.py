"""Shared HTTPS login and role checks for the station and phone."""
import base64
import io
import os
import re
import socket
from datetime import date
from ipaddress import IPv4Address
from pathlib import Path
from typing import Literal

import cv2
import zxingcpp
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from starlette.requests import HTTPConnection
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from backend.app.ai.decoder import parse_parcel_payload
from test_server.mobile_auth import Accounts, COOKIE, LIFETIME
from test_server.parcel_history import ParcelHistory, REGIONS
from test_server.web_build import DIST, PAGES


MANAGER_COMMANDS = {
    "/api/line/observe", "/api/line/start", "/api/line/stop", "/api/line/review-continue",
    "/api/system/estop", "/api/belt/stop", "/api/arm/home", "/api/line/grip/open", "/api/line/grip/close",
}


def manager_allowed(method, path):
    if method == "POST":
        return path in MANAGER_COMMANDS
    if method != "GET":
        return False
    return (path in {"/", "/api/line/status", "/api/line/readiness", "/api/line/frame/0", "/api/line/frame/1"}
            or path.startswith("/assets/")
            or bool(re.fullmatch(r"/api/cam/[01]/stream|/api/train-tay/history/auto-[0-9a-f]{32}/(image|alignment)", path)))


def viewer_allowed(method, path):
    # Live picture only. Line status stays restricted because it carries recipient details.
    return method == "GET" and path in {"/api/line/frame/0", "/api/line/frame/1"}


def native_request(connection):
    # Native HTTP never relies on ambient browser cookies.
    return connection.headers.get("x-station") == "app" and "origin" not in connection.headers


def session_token(connection):
    if native_request(connection):
        header = connection.headers.get("authorization", "")
        return header[7:] if header.startswith("Bearer ") else ""
    return connection.cookies.get(COOKIE, "")


def addresses():
    try:
        records = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        records = []
    ips = {IPv4Address(item[4][0]) for item in records}
    return [str(ip) for ip in sorted(ips) if ip.is_private and not ip.is_loopback and not ip.is_link_local]


def mobile_urls(port):
    host = os.getenv("HTTM_MOBILE_HOST")
    if host:
        import re
        if not re.fullmatch(r"[A-Za-z0-9.-]+", host) or not os.getenv("HTTM_TLS_CERT"):
            raise ValueError("HTTM_MOBILE_HOST cần tên máy hợp lệ và chứng chỉ riêng.")
    return [f"https://{ip}:{port}/mobile/" for ip in ([host] if host else addresses())]


def print_mobile_urls(port):
    print(f"Ma QR ket noi dien thoai: https://127.0.0.1:{port}/mobile/connect")
    for url in mobile_urls(port):
        print(f"  {url}")


class Login(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    password: str = Field(min_length=1, max_length=128)


class ChangePassword(BaseModel):
    current: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=12, max_length=128)


class AccountEdit(BaseModel):
    name: str = Field(min_length=3, max_length=40)
    role: Literal["viewer", "manager", "admin", "disabled"]
    password: str = Field(default="", max_length=128)


class Resolution(BaseModel):
    version: int = Field(ge=0)
    zone: Literal["BAC", "TRUNG", "NAM"]
    code: str = Field(default="", max_length=64)
    method: Literal["manual", "rescan"] = "manual"
    note: str = Field(default="", max_length=240)


def decode_rescan(data):
    try:
        with Image.open(io.BytesIO(data), formats=["JPEG"]) as photo:
            if max(photo.size) > 1800:
                raise ValueError
            codes = zxingcpp.read_barcodes(photo.convert("RGB"))
    except (OSError, ValueError, Image.DecompressionBombError):
        raise HTTPException(400, "Ảnh JPEG không hợp lệ hoặc vượt quá 1800 px.")
    if len(codes) != 1:
        raise HTTPException(422, "Cần thấy đúng một tem. Đưa camera lại gần và thử lại.")
    decoded = parse_parcel_payload(codes[0].text)
    code = decoded.tracking_code
    if not code or len(code) > 64 or not code.isprintable():
        raise HTTPException(422, "Tem chưa có mã vận đơn hợp lệ.")
    return {"code": code, "zone": decoded.zone if decoded.zone in REGIONS else None}


def mobile_app(station, snapshot, port, *, accounts=None, history=None, local_dashboard=False):
    accounts = accounts or Accounts()
    history = history or ParcelHistory()
    public = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    assets = Path(__file__).resolve().parents[1] / "mobile" / "public"
    local_hosts = {f"{host}:{port}" for host in ("127.0.0.1", "localhost", "[::1]")}
    if port == 443:
        local_hosts.update(("127.0.0.1", "localhost", "[::1]"))

    def direct_dashboard(connection):
        # Only the direct TLS listener can enable this. Never infer locality from proxy headers.
        headers = connection.headers
        host = headers.get("host", "").lower()
        return (
            local_dashboard and connection.client is not None
            and connection.client.host in ("127.0.0.1", "::1")
            and connection.scope["scheme"] in ("https", "wss")
            and host in local_hosts
            and headers.get("x-station", "web") == "web"
            and "authorization" not in headers
            and not any(key.startswith(("forwarded", "x-forwarded-", "x-real-ip", "via")) for key in headers)
            and headers.get("origin", "https://" + host) == "https://" + host
            and headers.get("sec-fetch-site") not in ("cross-site", "same-site")
        )

    def local_user():
        return {"name": "Máy chủ", "role": "admin", "local": True}

    @public.middleware("http")
    async def protect(request, call_next):
        if request.url.scheme != "https":
            return JSONResponse({"detail":"Cần kết nối HTTPS."},status_code=403)
        if request.method not in ("GET", "HEAD"):
            origin = request.headers.get("origin")
            client = "web" if request.url.path.startswith("/web/") else "mobile"
            if not (client == "mobile" and native_request(request)) and (request.headers.get("x-station") != client or
                    (origin and origin != "https://" + request.headers.get("host", ""))):
                return JSONResponse({"detail":"Yêu cầu không hợp lệ."}, status_code=403)
        result = await call_next(request)
        result.headers["Cache-Control"] = "no-store"
        result.headers["X-Content-Type-Options"] = "nosniff"
        result.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'")
        return result

    def authenticated(request: Request):
        if request.url.path.startswith("/web/") and direct_dashboard(request):
            return local_user()
        user = accounts.user(session_token(request))
        if not user:
            raise HTTPException(401, "Vui lòng đăng nhập lại.")
        return user

    def operator(user=Depends(authenticated)):
        if user["role"] not in ("manager", "admin"):
            raise HTTPException(403, "Tài khoản chỉ có quyền xem.")
        return user

    def administrator(user=Depends(authenticated)):
        if user["role"] != "admin":
            raise HTTPException(403, "Chỉ chủ quản được quản lý tài khoản.")
        return user

    @public.get("/login")
    @public.get("/account")
    def web_access():
        return FileResponse(DIST / "access.html")

    @public.get("/web/me")
    @public.get("/mobile/me")
    def identity(user=Depends(authenticated)):
        return user

    @public.get("/web/accounts")
    @public.get("/mobile/accounts")
    def directory(user=Depends(administrator)):
        return [{"name": name, "role": role} for name, role in accounts.list_users()]

    @public.post("/web/accounts")
    @public.post("/mobile/accounts")
    def edit_account(body: AccountEdit, user=Depends(administrator)):
        if body.name.strip().lower() == user["name"]:
            raise HTTPException(400, "Dùng mục đổi mật khẩu cá nhân cho tài khoản đang đăng nhập.")
        try:
            accounts.save(body.name, body.role, body.password)
        except ValueError as error:
            raise HTTPException(400, str(error))
        return {"ok": True}

    @public.post("/web/password")
    @public.post("/mobile/password")
    def change_password(body: ChangePassword, response: Response, user=Depends(authenticated)):
        if user.get("local"):
            raise HTTPException(400, "Máy chủ không có mật khẩu cá nhân.")
        if body.password == body.current:
            raise HTTPException(400, "Hãy chọn mật khẩu mới khác mật khẩu cũ.")
        try:
            accounts.save(user["name"], user["role"], body.password, current=body.current)
        except ValueError as error:
            raise HTTPException(400, str(error))
        response.delete_cookie(COOKIE, secure=True, httponly=True, samesite="strict")
        return {"ok": True}

    @public.get("/mobile/station")
    def identify_station():
        return {"service": "httm-station", "version": 1}

    @public.post("/web/login")
    @public.post("/mobile/login")
    def login(body: Login, request: Request, response: Response):
        try:
            token = accounts.login(body.name, body.password, request.client.host)
        except TimeoutError:
            raise HTTPException(429, "Thử đăng nhập quá nhiều lần. Chờ một phút rồi thử lại.")
        if not token:
            raise HTTPException(401, "Sai tên đăng nhập hoặc mật khẩu.")
        if native_request(request):
            return {"token": token, "user": accounts.user(token)}
        response.set_cookie(COOKIE, token, secure=True, httponly=True, samesite="strict", max_age=LIFETIME)
        return accounts.user(token)

    @public.post("/web/logout")
    @public.post("/mobile/logout")
    def logout(request: Request, response: Response):
        accounts.logout(session_token(request))
        response.delete_cookie(COOKIE, secure=True, httponly=True, samesite="strict")
        return {"ok": True}

    @public.get("/mobile/connect")
    def connect(request: Request):
        if not request.client or request.client.host not in ("127.0.0.1", "::1"):
            raise HTTPException(404)
        cards = []
        for url in mobile_urls(port):
            qr = cv2.QRCodeEncoder_create().encode(url)
            qr = cv2.copyMakeBorder(qr, 4, 4, 4, 4, cv2.BORDER_CONSTANT, value=255)
            qr = cv2.resize(qr, None, fx=6, fy=6, interpolation=cv2.INTER_NEAREST)
            image = base64.b64encode(cv2.imencode(".png", qr)[1]).decode("ascii")
            cards.append(f'<figure><img src="data:image/png;base64,{image}" alt="QR {url}">'
                         f'<figcaption>{url}</figcaption></figure>')
        html = """<!doctype html><html lang="vi"><meta charset="utf-8">
        <title>Kết nối điện thoại</title><link rel="stylesheet" href="monitor.css">
        <main class="wrap"><h1>Kết nối điện thoại</h1>
        <p>Quét mã ứng với IPv4 của mạng Wi-Fi riêng rồi đăng nhập.</p>
        <p>Nếu địa chỉ IP đổi, khởi động lại trạm để cấp lại chứng chỉ. Xem hướng dẫn trong mobile/README.md.</p>"""
        return HTMLResponse(html + ("".join(cards) or "<p>Chưa tìm thấy IPv4 mạng riêng.</p>")
                            + '<a href="/">Về trang Vận hành</a></main></html>')

    @public.get("/web/status")
    @public.get("/mobile/status")
    async def status(user=Depends(authenticated)):
        totals = await run_in_threadpool(history.totals)
        return {**snapshot(), "user": user, "totals": totals}

    @public.get("/web/history")
    @public.get("/mobile/history")
    def records(search: str = Query("", max_length=64), day: date | None = None,
                zone: Literal["BAC","TRUNG","NAM","ERROR"] | None = None,
                pending: bool = False, before: int | None = Query(None, ge=1),
                user=Depends(authenticated)):
        return history.records(search, day, zone, pending, before)

    @public.get("/mobile/history/{parcel_id}")
    def detail(parcel_id: int, user=Depends(authenticated)):
        item = history.detail(parcel_id)
        if not item:
            raise HTTPException(404, "Không tìm thấy kiện.")
        return item

    @public.get("/mobile/history/{parcel_id}/photo")
    def photo(parcel_id: int, user=Depends(operator)):
        image = history.photo(parcel_id)
        if not image:
            raise HTTPException(404, "Không có ảnh.")
        return Response(image, media_type="image/jpeg")

    @public.post("/mobile/rescan")
    async def rescan(request: Request, user=Depends(operator)):
        if request.headers.get("content-type") != "image/jpeg":
            raise HTTPException(415, "Chỉ nhận ảnh JPEG.")
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > 2_000_000:
                raise HTTPException(413, "Ảnh quá lớn.")
            data.extend(chunk)
        return await run_in_threadpool(decode_rescan, data)

    @public.patch("/mobile/history/{parcel_id}/resolve")
    def resolve(parcel_id: int, body: Resolution, user=Depends(operator)):
        code = body.code.strip()
        if (code and not code.isprintable()) or (body.method == "rescan" and not code):
            raise HTTPException(422, "Mã vận đơn không hợp lệ.")
        try:
            return history.resolve(parcel_id, user["name"], body.version, body.zone,
                                   code, body.method, body.note.strip())
        except KeyError:
            raise HTTPException(404, "Không tìm thấy kiện.")
        except ValueError as exc:
            raise HTTPException(409, str(exc))

    @public.get("/mobile/manifest.webmanifest")
    async def manifest():
        return FileResponse(assets / "manifest.webmanifest", media_type="application/manifest+json")

    public.mount("/mobile", StaticFiles(directory=assets, html=True))
    public.mount("/assets", StaticFiles(directory=DIST / "assets", check_dir=False))
    web_pages = {"/" if name == "index" else "/" + name for name in PAGES}

    async def dispatch(scope, receive, send):
        if scope["type"] == "lifespan":
            return await station(scope, receive, send)
        path = scope.get("path", "")
        monitor = path == "/mobile" or path.startswith("/mobile/")
        socket = scope["type"] == "websocket"
        web = path in ("/login", "/account") or path.startswith(("/web/", "/assets/"))
        if (monitor or web) and not socket:
            return await public(scope, receive, send)
        connection = HTTPConnection(scope)
        token = session_token(connection)
        local = direct_dashboard(connection)
        if local:
            user = local_user()
        else:
            user = await run_in_threadpool(accounts.user, token) if token else None
        role = user and user["role"]
        method = scope.get("method")
        same_origin = connection.headers.get("origin") == "https://" + connection.headers.get("host", "")
        if socket:
            if scope["scheme"] != "wss" or role != "admin" or not same_origin or path != "/ws/logs":
                return await send({"type": "websocket.close", "code": 1008})
        elif scope["scheme"] != "https" or (method not in ("GET", "HEAD") and not (same_origin or native_request(connection))):
            return await JSONResponse({"detail": "Cần HTTPS cùng nguồn."}, 403)(scope, receive, send)
        elif role != "admin" and not (role == "manager" and manager_allowed(method, path)) \
                and not (role == "viewer" and viewer_allowed(method, path)):
            if method == "GET" and (path == "/" or (not user and not path.startswith("/api/"))):
                target = "/account" if user else "/login"
                if not user and path in web_pages and path != "/":
                    target += "?next=" + path
                return await RedirectResponse(target, 303)(scope, receive, send)
            error = "Không đủ quyền." if user else "Vui lòng đăng nhập lại."
            return await JSONResponse({"detail": error}, 403 if user else 401)(scope, receive, send)
        if role == "manager" and path == "/api/line/start" and connection.query_params.get("mode", "pick") != "pick":
            return await JSONResponse({"detail": "Chỉ chủ quản được huấn luyện."}, 403)(scope, receive, send)
        scope["station_role"] = role
        scope["station_session"] = lambda: local or accounts.user(token) == user

        async def protected_send(message):
            if message["type"] == "http.response.start":
                message["headers"].append((b"content-security-policy", b"frame-ancestors 'none'"))
            await send(message)

        await station(scope, receive, protected_send)

    return dispatch
