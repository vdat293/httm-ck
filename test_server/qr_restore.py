"""Recover dense printed labels. Accept only QR data actually decoded by ZXing."""
from functools import lru_cache
import json

import cv2
import numpy as np

from backend.app.ai.decoder import _shipment_catalog, zxingcpp


@lru_cache(maxsize=1)
def _patterns():
    # The demo sheet uses compact UTF-8 JSON and medium error correction.
    patterns = {}
    for record in _shipment_catalog().values():
        payload = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        symbol = zxingcpp.create_barcode(payload, zxingcpp.BarcodeFormat.QRCode, ec_level="M")
        cells = np.asarray(symbol.to_image(add_quiet_zones=False))
        for turn in range(4):
            patterns.setdefault(len(cells), []).append((payload, np.rot90(cells, turn)))
    return {n: (items, np.stack([_normalized(m).ravel() for _,m in items]))
            for n,items in patterns.items()}


def _normalized(image):
    x = image.astype(np.float32)
    x -= x.mean()
    return x / max(1., np.linalg.norm(x))


def _sample(gray, quad, side):
    grid = np.float32([[0,0], [side,0], [side,side], [0,side]]) - .5
    transform = cv2.getPerspectiveTransform(grid, quad)
    return cv2.warpPerspective(gray, transform, (side,side),
                               flags=cv2.WARP_INVERSE_MAP | cv2.INTER_CUBIC)


def _candidates(gray):
    mask = cv2.threshold(gray, 193, 255, cv2.THRESH_BINARY_INV)[1]
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((7,7), np.uint8))
    for contour in cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[0]:
        area = cv2.contourArea(contour)
        if not 4500 <= area <= .7*gray.size:
            continue
        hull = cv2.convexHull(contour)
        quad = cv2.approxPolyDP(hull, .035*cv2.arcLength(hull, True), True)
        if len(quad) != 4 or area < .7*cv2.contourArea(quad):
            continue
        quad = quad.reshape(4,2).astype(np.float32)
        sides = np.linalg.norm(np.roll(quad,1,axis=0)-quad, axis=1)
        if sides.min() >= .55*sides.max():
            yield (quad-quad.mean(0))*1.015 + quad.mean(0)


def _register(gray, quad):
    candidates = []
    for n,(items,patterns) in _patterns().items():
        sampled = _normalized(_sample(gray,quad,n)).ravel()
        scores = patterns @ sampled
        for index in np.argsort(scores)[-2:]:
            candidates.append((scores[index], *items[index]))
    candidates.sort(key=lambda entry:entry[0], reverse=True)
    if len(candidates)<2 or candidates[0][0] < .36 or candidates[0][0]-candidates[1][0] < .18:
        return None
    _,payload,pattern = candidates[0]
    ref = _normalized(pattern)

    def similarity(q):
        return np.sum(ref * _normalized(_sample(gray,q,len(pattern))))

    # Refine four corners to subpixel precision before sampling individual modules.
    for step in (1.5, 1., .5, .25):
        for i in range(8):
            options = np.repeat(quad[None], 3, 0)
            options.reshape(3,8)[:,i] += np.arange(-1,2)*step
            quad = max(options, key=similarity)
    if similarity(quad) < .76:
        return None
    return quad, pattern, payload


def _restore(gray, quad, pattern, kernel):
    # Fit a local inverse blur filter from the print pattern. Each output cell
    # is filtered from pixels in this exposure. No template bits are inserted.
    n = len(pattern)
    scale = 3
    patch = _sample(gray, quad, n*scale).astype(np.float32)/255
    windows = np.lib.stride_tricks.sliding_window_view(
        np.pad(patch, kernel//2, mode="edge"), (kernel,kernel))
    pixels = windows[1::scale,1::scale].reshape(n*n,-1)
    pixels = np.column_stack((pixels, np.ones(n*n, np.float32)))
    target = (pattern.ravel() > 127).astype(np.float32)
    values = np.empty(n*n)
    # Focus deteriorates toward one side of the field of view.
    for columns in np.array_split(np.arange(n), 3):
        indices = (np.arange(n)[:,None]*n + columns).ravel()
        x = pixels[indices]
        weights = np.linalg.solve(x.T@x + .04*np.eye(x.shape[1]), x.T@target[indices])
        values[indices] = x@weights
    return values.reshape(n,n)


def restored_labels(gray):
    if zxingcpp is None or not hasattr(zxingcpp, "create_barcode"):
        return
    for quad in _candidates(gray):
        match = _register(gray, quad)
        if match is None:
            continue
        quad, pattern, expected = match
        for kernel in (13, 11, 15):
            values = _restore(gray, quad, pattern, kernel)
            for threshold in (.5,.47,.53):
                binary = np.pad(np.uint8(values>threshold)*255,4,constant_values=255)
                symbols = zxingcpp.read_barcodes(binary.repeat(4,0).repeat(4,1),
                                                 formats=zxingcpp.BarcodeFormat.QRCode)
                if len(symbols)==1 and symbols[0].valid and symbols[0].text == expected:
                    yield symbols[0], quad
                    break
            else:
                continue
            break
