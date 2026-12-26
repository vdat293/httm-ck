"""Decode dense labels from the same exposure as the calibrated preview."""
from itertools import chain

import cv2
import numpy as np

from test_server.qr_restore import channel_labels, glare_labels, rectified_labels, restored_labels
from backend.app.ai.decoder import parse_parcel_payload, zxingcpp


def detail_codes(jpeg, size, bounds=None):
    if not jpeg or zxingcpp is None:
        return []
    image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        return []
    width, height = size
    sx, sy = image.shape[1] / width, image.shape[0] / height
    x, y, right, bottom = bounds or (0, 0, width, height)
    left, top = round(x*sx), round(y*sy)
    left, top = max(0, left), max(0, top)
    if right*sx <= left or bottom*sy <= top:
        return []
    crop = image[top:round(bottom*sy), left:round(right*sx)]
    if crop.size == 0:
        return []
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)

    def read(view, scale, *, invert=False):
        results = []
        formats = {"formats": zxingcpp.BarcodeFormat.QRCode} if scale > 1 else {}
        for symbol in zxingcpp.read_barcodes(view, try_invert=invert, try_downscale=False, **formats):
            if not symbol.valid or not symbol.text:
                continue
            code = parse_parcel_payload(symbol.text, str(symbol.format))
            code.symbology = str(symbol.format)
            pos = symbol.position
            code.bbox = [(round((left + p.x/scale)/sx), round((top + p.y/scale)/sy))
                         for p in (pos.top_left, pos.top_right, pos.bottom_right, pos.bottom_left)]
            results.append(code)
        return results

    codes = read(gray, 1, invert=True)
    if not codes and 24 <= min(gray.shape) and gray.size <= 800_000:
        # Uneven illumination, faint print, inverted labels. Preserve original geometry.
        background = cv2.GaussianBlur(gray, (0, 0), 9)
        flat = cv2.divide(gray, np.maximum(background, 1), scale=160)
        for view in (cv2.normalize(flat, None, 0, 255, cv2.NORM_MINMAX),
                     cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                           cv2.THRESH_BINARY, 31, 4)):
            codes = read(view, 1, invert=True)
            if codes:
                break
    if not codes:
        for symbol, quad in chain(rectified_labels(gray), glare_labels(gray), restored_labels(gray)):
            code = parse_parcel_payload(symbol.text, "QR")
            code.symbology = str(symbol.format)
            code.bbox = [(round((left+float(u))/sx), round((top+float(v))/sy)) for u,v in quad]
            codes.append(code)
    if codes or gray.size > 800_000:
        return codes
    # The webcam blurs narrow rows more than columns. Recover their contrast
    # before binarization. Only return payloads validated by the decoder.
    large = cv2.resize(gray, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    for sigma_x, sigma_y in ((1.6, 5), (2, 6), (.8, 5)):
        blur = cv2.GaussianBlur(large, (0, 0), sigma_x, sigmaY=sigma_y)
        for gain in (2.5, 3.5, 4.5):
            sharp = cv2.addWeighted(large, 1+gain, blur, -gain, 0)
            for threshold in (155, 160, 150, 165):
                codes = read(cv2.threshold(sharp, threshold, 255, cv2.THRESH_BINARY)[1], 2)
                if codes:
                    return codes
    return []


def preview_codes(crop, *, channels_only=False):
    """Fallback for devices without a separate HD stream."""
    from backend.app.ai.decoder import decode_image_codes

    codes = [] if channels_only else decode_image_codes(crop)
    if codes or crop is None or not crop.size:
        return codes
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    variants = channel_labels(crop) if channels_only else chain(rectified_labels(gray), glare_labels(gray), channel_labels(crop))
    for symbol, quad in variants:
        code = parse_parcel_payload(symbol.text, "QR")
        code.symbology = str(symbol.format)
        code.bbox = [(round(float(x)), round(float(y))) for x, y in quad]
        codes.append(code)
    return codes
