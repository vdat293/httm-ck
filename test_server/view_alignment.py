"""Map each fresh camera image directly into the original teaching coordinates."""
from __future__ import annotations

import json
import math

import cv2
import numpy as np

MARKER_IDS = (0, 1, 2, 3)  # clockwise from top left
MAX_RAIL_SHIFT = 32
MAX_TAG_SHIFT = 85
MAX_ERROR = 2.0


def project(matrix, points):
    pts = np.asarray(points, np.float64)
    return cv2.perspectiveTransform(pts.reshape(1, -1, 2), matrix).reshape(pts.shape)


def rectify(image, view):
    if view["state"] == "blocked":
        raise ValueError(view["message"])
    if view.get("drift", 0) < .1:
        return image
    return cv2.warpPerspective(image, np.asarray(view["matrix"]), image.shape[1::-1])


def markers(gray):
    params = cv2.aruco.DetectorParameters()
    params.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
    dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
    corners, ids, _ = cv2.aruco.ArucoDetector(dictionary, params).detectMarkers(gray)
    found = {}
    for key, box in zip(ids.ravel() if ids is not None else [], corners):
        key = int(key)
        if key not in MARKER_IDS:
            continue
        if key in found:
            raise ValueError(f"Trùng mã ArUco {key}. Chỉ dùng một bộ mã.")
        if cv2.contourArea(box) < 18**2:
            raise ValueError(f"Mã {key} quá nhỏ. Dùng mã lớn hơn hoặc kiểm tra tiêu cự.")
        found[key] = box.reshape(4, 2)
    return found


def ordered_boxes(found, shape):
    boxes = np.array([found[i] for i in MARKER_IDS])
    h, w = shape
    centers = boxes.mean(axis=1).astype(np.float32)
    if (not cv2.isContourConvex(centers) or cv2.contourArea(centers, oriented=True) < .22*w*h
            or cv2.pointPolygonTest(centers, (w/2, h/2), False) < 0
            or not np.array_equal(centers > [w/2, h/2], [[0,0],[1,0],[1,1],[0,1]])):
        raise ValueError("Đặt mã 0, 1, 2, 3 theo chiều kim đồng hồ từ góc trên trái, bao quanh vùng gắp.")
    return boxes


def probes(shape):
    h, w = shape
    return np.float64([[0, 0], [w-1, 0], [w-1, h-1], [0, h-1], [w/2, h/2]])


def validate(matrix, shape, limit):
    if matrix is None or not np.isfinite(matrix).all() or abs(matrix[2, 2]) < 1e-8:
        raise ValueError("Không tìm được phép hiệu chỉnh ổn định.")
    matrix = matrix / matrix[2, 2]
    grid = probes(shape)
    mapped = project(matrix, grid)
    drift = float(np.max(np.linalg.norm(mapped-grid, axis=1)))
    # Bound perspective distortion over the full image, not only at detected points.
    if (not np.isfinite(mapped).all() or drift > limit
            or np.max(np.abs(grid @ matrix[2, :2])) > .12):
        raise ValueError("Camera lệch quá xa khung chuẩn. Đưa camera về gần vị trí cũ.")
    for pt, dst in zip(grid, mapped):
        jac = project(matrix, pt + np.eye(2)) - dst
        scales = np.linalg.svd(jac, compute_uv=False)
        if np.linalg.det(jac) <= 0 or scales.min() < .84 or scales.max() > 1.18:
            raise ValueError("Góc nhìn hoặc tỷ lệ ảnh thay đổi quá lớn.")
    return drift


def peak_offset(left, peak, right):
    """Vertex of the local correlation parabola in pixel units."""
    curvature = float(left) - 2*peak + float(right)
    if curvature >= -1e-7:
        return 0.
    return .5*(float(left)-float(right))/curvature


def rail_matches(ref, gray, marks, radius):
    observed = []
    for x, y in marks:
        patch = ref[y-22:y+22, x-22:x+22]
        left, top = max(x-22-radius, 0), max(y-22-radius, 0)
        window = gray[top:y+22+radius, left:x+22+radius]
        scores = cv2.matchTemplate(window, patch, cv2.TM_CCOEFF_NORMED)
        _, score, _, (a, b) = cv2.minMaxLoc(scores)
        if patch.std() < 8 or score < .80:
            raise ValueError("Mốc tự nhiên bị che hoặc sai khung. Kiểm tra camera và các mã.")
        # Keep subpixel precision through both fits and the final residual check.
        dx = peak_offset(scores[b,a-1], score, scores[b,a+1]) if 0 < a < scores.shape[1]-1 else 0.
        dy = peak_offset(scores[b-1,a], score, scores[b+1,a]) if 0 < b < scores.shape[0]-1 else 0.
        observed.append([left+a+22+dx, top+b+22+dy])
    return np.float64(observed)


def align_rails(ref, gray, marks):
    """Refine rotation by rematching once after the initial similarity fit."""
    expected = np.float64(marks)
    matrix = np.eye(3)
    for radius in (36, 6):
        warped = gray if radius == 36 else cv2.warpPerspective(gray, matrix, gray.shape[::-1])
        observed = rail_matches(ref, warped, marks, radius)
        fit, inliers = cv2.estimateAffinePartial2D(observed, expected, method=cv2.RANSAC,
                                                  ransacReprojThreshold=2.5)
        if fit is None or inliers.sum() < 4:
            raise ValueError("Các mốc tự nhiên không khớp nhau.")
        matrix = np.vstack((fit, [0., 0., 1.])) @ matrix
        validate(matrix, gray.shape, MAX_RAIL_SHIFT)
    corrected = cv2.warpPerspective(gray, matrix, gray.shape[::-1])
    residual = rail_matches(ref, corrected, marks, 6) - expected
    error = float(np.max(np.linalg.norm(residual, axis=1)))
    if error > MAX_ERROR:
        raise ValueError("Sai số sau hiệu chỉnh mốc tự nhiên vượt 2 px.")
    return matrix, error


def align_tags(current, saved, shape):
    src, dst = current.reshape(-1, 2), saved.reshape(-1, 2)
    matrix, mask = cv2.findHomography(src, dst, cv2.RANSAC, 2.0)
    validate(matrix, shape, MAX_TAG_SHIFT)
    error = float(np.max(np.linalg.norm(project(matrix, src)-dst, axis=1)))
    if mask.sum() < 14 or error > MAX_ERROR:
        raise ValueError("Bốn mã không còn đồng nhất. Kiểm tra vị trí từng mã.")
    return matrix, error


def check_view(reference, uid, image):
    if reference is None:
        return {"state": "unset", "message": "Bộ mẫu chưa có khung chuẩn."}
    if image is None or uid != reference["camera"] or image.shape[1::-1] != (reference["width"], reference["height"]):
        return {"state": "blocked", "message": "Sai camera hoặc độ phân giải so với khung chuẩn."}
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    ref = cv2.imdecode(np.frombuffer(reference["jpeg"], np.uint8), cv2.IMREAD_GRAYSCALE)
    if ref is None or ref.shape != gray.shape:
        return {"state": "blocked", "message": "Không đọc được khung chuẩn."}
    registered = bool(reference["aruco"])
    info = {"registered": registered, "ids": []}
    try:
        found = markers(gray)
        info["ids"] = sorted(found)
        saved = np.float64(json.loads(reference["aruco"])) if registered else None
        marks = json.loads(reference["marks"])
        if registered and len(found) == 4:
            matrix, error = align_tags(ordered_boxes(found, gray.shape), saved, gray.shape)
            method, label = "aruco", "ArUco · 4 mã"
            # A whole sheet of markers moving independently must not silently redefine the belt.
            try:
                rail_matrix, _ = align_rails(ref, gray, marks)
            except ValueError:
                rail_matrix = None
            if rail_matrix is not None:
                grid = probes(gray.shape)
                if np.max(np.linalg.norm(project(matrix, grid)-project(rail_matrix, grid), axis=1)) > 5:
                    raise ValueError("Mã và khung băng không đồng nhất. Kiểm tra vị trí các mã.")
        else:
            matrix, error = align_rails(ref, gray, marks)
            method, label = "rails", "5 mốc tự nhiên"
            if registered:
                for i, box in found.items():
                    if np.linalg.norm(project(matrix, box)-saved[i], axis=1).max() > 3:
                        raise ValueError("Mã còn thấy không khớp với khung băng.")
            elif len(found) == 4:
                info["candidate"] = project(matrix, ordered_boxes(found, gray.shape)).tolist()
        drift = validate(matrix, gray.shape, MAX_TAG_SHIFT if method == "aruco" else MAX_RAIL_SHIFT)
        return dict(**info, state="ok", method=method, drift=round(drift, 2),
                    error=round(error, 2), matrix=matrix.tolist(),
                    message=f"{label} · bù {drift:.1f} px · sai số mốc {error:.1f} px")
    except (ValueError, cv2.error, np.linalg.LinAlgError) as exc:
        return dict(**info, state="blocked", message=str(exc) if isinstance(exc, ValueError)
                    else "Không xác minh được khung camera.")
