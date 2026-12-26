"""Loopback-only HTTPS station with disposable accounts, 12 labels and no hardware."""
import sys
import tempfile
import time
from pathlib import Path

import cv2
import uvicorn
from fastapi import FastAPI, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from backend.app.ai.decoder import decode_image
from test_server.batch_scan import BatchScan
from test_server.mobile_auth import Accounts
from test_server.mobile_tls import certificate
from test_server.mobile_view import mobile_app
from test_server.parcel_history import ParcelHistory

if __name__ == "__main__":
    folder = Path(sys.argv[1])
    accounts = Accounts(folder)
    accounts.save("operator", "manager", "test-password-only")
    accounts.save("owner", "admin", "test-password-only")
    accounts.save("viewer", "viewer", "test-password-only")
    store = ParcelHistory(folder / "records.db")
    scan = BatchScan(None, lambda msg: None)
    scan.persist = lambda action, *args: getattr(store, action)(*args)
    for i in range(1, 13):
        image = cv2.imread(f"qr/{260100+i}.png")
        parcel = decode_image(image)
        obj = dict(track_id=i, binding_state="locked", zone=parcel.zone, tracking_code=parcel.tracking_code)
        scan.record({"frame_size": image.shape[1::-1], "objects": [obj]}, time.time(),
                    cv2.imencode(".jpg", image)[1].tobytes())

    def snapshot():
        return dict(online=True, observing=True, belt="STOPPED", counts=scan.zone_counts, recent=list(scan.recent))

    cert, key = certificate([], folder)
    port = int(sys.argv[2])
    code = cv2.QRCodeEncoder_create().encode(f"https://127.0.0.1:{port}/mobile/")
    code = cv2.copyMakeBorder(code, 4, 4, 4, 4, cv2.BORDER_CONSTANT, value=255)
    cv2.imwrite(str(folder / "pair.png"), cv2.resize(code, None, fx=8, fy=8, interpolation=cv2.INTER_NEAREST))
    station = FastAPI()
    station.mount("/assets", StaticFiles(directory="web/dist/assets"))

    @station.get("/")
    def line():
        return FileResponse("web/dist/index.html")

    @station.get("/api/line/status")
    def status():
        return {**snapshot(), "cameras": [{"active": True}, {"active": False}], "events": [], "scan_slot": 0}

    @station.get("/api/line/readiness")
    def readiness():
        return {"ready": True}

    @station.get("/api/line/frame/0")
    def frame():
        return Response(cv2.imencode(".jpg", image)[1].tobytes(), media_type="image/jpeg")

    @station.post("/api/system/estop")
    def stop():
        return {"ok": True}

    service = mobile_app(station, snapshot, port, accounts=accounts, history=store,
                         local_dashboard="--local-dashboard" in sys.argv[3:])
    uvicorn.run(service, host="127.0.0.1", port=port, ssl_certfile=cert, ssl_keyfile=key, proxy_headers=False,
                log_level="warning")
