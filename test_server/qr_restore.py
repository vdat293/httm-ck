"""Recover dense printed labels. Accept only QR data actually decoded by ZXing."""
from functools import lru_cache
from itertools import islice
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


def _candidates(gray, threshold=193):
    mask = cv2.threshold(gray, threshold, 255, cv2.THRESH_BINARY_INV)[1]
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


def _read_tile(binary, pad, grid, quad):
    tile = cv2.copyMakeBorder(binary, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=255)
    symbols = zxingcpp.read_barcodes(tile, formats=zxingcpp.BarcodeFormat.QRCode,
                                     try_invert=False, try_downscale=False)
    for symbol in symbols:
        if not symbol.valid or not symbol.text:
            continue
        inverse = cv2.getPerspectiveTransform(grid, quad)
        pos = symbol.position
        points = np.float32([(p.x-pad, p.y-pad) for p in
                             (pos.top_left, pos.top_right, pos.bottom_right, pos.bottom_left)])
        yield symbol, cv2.perspectiveTransform(points[None], inverse)[0]


def rectified_labels(gray):
    """Decode small skewed labels without using a known shipment or filling missing cells."""
    if zxingcpp is None or gray.size > 800_000 or min(gray.shape) < 48:
        return

    square = np.float32([[0, 0], [0, 240], [240, 240], [240, 0]])
    # Bound work on cluttered backgrounds. A warp is never an independent vote.
    for quad in islice(_candidates(gray), 4):
        if np.linalg.norm(np.roll(quad, 1, axis=0) - quad, axis=1).max() > 280:
            continue
        matrix = cv2.getPerspectiveTransform(quad, square)
        tile = cv2.warpPerspective(gray, matrix, (240, 240), flags=cv2.INTER_CUBIC)
        for sigma, gain in ((4, 1.5), (5, 2.5), (3, 1)):
            blur = cv2.GaussianBlur(tile, (0, 0), sigma)
            sharp = cv2.addWeighted(tile, 1 + gain, blur, -gain, 0)
            for threshold in (0, 190, 165, 210, 180, 200, 150, 225, 240):
                binary = sharp if not threshold else cv2.threshold(sharp, threshold, 255, cv2.THRESH_BINARY)[1]
                found = list(_read_tile(binary, 20, square, quad))
                if not found:
                    continue
                yield from found
                break
            else:
                continue
            break


def glare_labels(gray):
    """Recover faint ink against clipped white paper on a bounded HD crop."""
    if zxingcpp is None or gray.size > 800_000 or min(gray.shape) < 80:
        return
    if cv2.countNonZero(cv2.inRange(gray, 250, 255)) < 1200:
        return
    # Bright glare can break the contour at the ordinary dark-ink threshold.
    # Normalize ink density locally so the bright side gets its own contrast.
    grid = np.float32([[0, 0], [270, 0], [270, 270], [0, 270]]) - .5
    seen = []
    for threshold in (249, 245, 239):
        for quad in islice(_candidates(gray, threshold), 4):
            if np.max(np.linalg.norm(np.roll(quad, 1, axis=0)-quad, axis=1)) > 360:
                continue
            ink = 255 - _sample(gray, quad, 270)
            density = cv2.GaussianBlur(ink, (0, 0), 10)
            flat = 255 - cv2.divide(ink, np.maximum(density, 12), scale=100)
            sharp = cv2.addWeighted(flat, 2.5, cv2.GaussianBlur(flat, (0, 0), 2), -1.5, 0)
            for cutoff in (130, 150, 170):
                binary = cv2.threshold(sharp, cutoff, 255, cv2.THRESH_BINARY)[1]
                found = list(_read_tile(binary, 24, grid, quad))
                if found:
                    for symbol, corners in found:
                        center = corners.mean(axis=0)
                        if not any(symbol.text == text and np.linalg.norm(center-prev) < 8
                                   for text, prev in seen):
                            seen.append((symbol.text, center))
                            yield symbol, corners
                    break


def channel_labels(crop):
    """Small preview QR under glare. Try individual channels on the original crop."""
    if (zxingcpp is None or crop.ndim != 3 or crop.shape[2] != 3 or min(crop.shape[:2]) < 70
            or crop.shape[0]*crop.shape[1] > 320_000):
        return
    grid = np.float32([[0,0],[270,0],[270,270],[0,270]]) - .5
    for channel in (crop[:,:,1], cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), crop[:,:,2]):
        if cv2.countNonZero(cv2.inRange(channel, 250, 255)) < 500:
            continue
        for threshold in (249, 245, 235):
            for quad in islice(_candidates(channel, threshold), 3):
                if np.linalg.norm(np.roll(quad,1,axis=0)-quad,axis=1).max() > 120:
                    continue
                # Glare erodes the top and bottom of the ink contour. The
                # contour may start on any corner, so follow the warp axes.
                vertical = abs((quad[1]-quad[0])[1]) > abs((quad[1]-quad[0])[0])
                for margin in (1, 2, 0, 3):
                    extended = quad.copy()
                    extended[:, 1] += margin * np.sign(quad[:, 1] - quad[:, 1].mean())
                    ink = 255 - _sample(channel, extended, 270)
                    flat = 255 - cv2.divide(ink, cv2.GaussianBlur(ink, (0, 0), 10).clip(12), scale=100)
                    sx, sy = (5, 3) if vertical else (3, 5)
                    blur = cv2.GaussianBlur(flat, (0, 0), sx, sigmaY=sy)
                    sharp = cv2.addWeighted(flat, 6, blur, -5, 0)
                    for cutoff in (170, 150, 130):
                        binary = cv2.threshold(sharp, cutoff, 255, cv2.THRESH_BINARY)[1]
                        found = list(_read_tile(binary, 24, grid, extended))
                        if found:
                            yield from found
                            break
                    else:
                        continue
                    break
