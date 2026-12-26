"""Map each fresh camera image directly into the original teaching coordinates."""
from __future__ import annotations

import json
import math
import re

import cv2
import numpy as np

MARKER_IDS = (0, 1, 2, 3)  # clockwise from top left
MAX_RAIL_SHIFT = 32
MAX_TAG_SHIFT = 85
MAX_ERROR = 2.0


def same_camera_model(uid, saved):
    """AVFoundation encodes USB location followed by the vendor and product IDs.
    Matching a model only selects a candidate. Every frame still needs registration.
    """
    if uid == saved:
        return True
    return bool(all(re.fullmatch(r"0x[0-9a-fA-F]{9,16}", value or "") for value in (uid, saved))
                and uid[-8:].lower() == saved[-8:].lower())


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


def align_rails(ref, gray, marks, *, limit=MAX_RAIL_SHIFT):
    """Re-measure the anchors on the original image after each refinement."""
    expected = np.float64(marks)
    matrix = np.eye(3)
    # A bright roller can shift a correlation peak after the first warp.
    # Re-fit only small residuals, always rechecking all four anchors.
    for iteration in range(5 if len(marks) == 4 else 3):
        radius = limit + 4 if iteration == 0 else 6
        warped = gray if radius != 6 else cv2.warpPerspective(gray, matrix, gray.shape[::-1])
        observed = rail_matches(ref, warped, marks, radius)
        if iteration >= 2:
            error = float(np.max(np.linalg.norm(observed - expected, axis=1)))
            if error <= MAX_ERROR:
                return matrix, error
            if len(marks) != 4 or error > 3 or iteration == 4:
                raise ValueError("Sai số sau hiệu chỉnh mốc tự nhiên vượt 2 px.")
        if len(marks) == 4:
            # Fit all four fixed anchors. RANSAC can discard one even when
            # the least-squares residuals of all four are below two pixels.
            x, y = observed.T
            design = np.zeros((8, 4))
            design[::2] = np.column_stack((x, -y, np.ones(4), np.zeros(4)))
            design[1::2] = np.column_stack((y, x, np.zeros(4), np.ones(4)))
            a, b, tx, ty = np.linalg.lstsq(design, expected.ravel(), rcond=None)[0]
            fit = np.array([[a, -b, tx], [b, a, ty]])
        else:
            fit, inliers = cv2.estimateAffinePartial2D(observed, expected, method=cv2.RANSAC,
                                                      ransacReprojThreshold=2.5)
            if fit is None or inliers.sum() < 4:
                raise ValueError("Các mốc tự nhiên không khớp nhau.")
        matrix = np.vstack((fit, [0., 0., 1.])) @ matrix
        validate(matrix, gray.shape, limit)
    raise ValueError("Không hội tụ khi khớp mốc khung băng.")


def align_tags(current, saved, shape):
    src, dst = current.reshape(-1, 2), saved.reshape(-1, 2)
    matrix, mask = cv2.findHomography(src, dst, cv2.RANSAC, 2.0)
    validate(matrix, shape, MAX_TAG_SHIFT)
    error = float(np.max(np.linalg.norm(project(matrix, src)-dst, axis=1)))
    if mask.sum() < 14 or error > MAX_ERROR:
        raise ValueError("Bốn mã không còn đồng nhất. Kiểm tra vị trí từng mã.")
    return matrix, error


def belt_edges(image):
    """Measure the green deck on both sides, clear of the parcel and the end roller."""
    mask = cv2.inRange(cv2.cvtColor(image, cv2.COLOR_BGR2HSV), (45, 30, 20), (100, 255, 255))
    # Reject isolated reflections and narrow green streaks on the frame.
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((9, 5), np.uint8))
    strips = mask > 0
    top = strips.argmax(axis=0)
    bottom = len(mask)-1-strips[::-1].argmax(axis=0)
    # Empty columns also have argmax == 0. Never count them as edges.
    valid = (strips.sum(axis=0) > 90) & (top > 10) & (bottom < len(mask)-10)
    return np.where(valid, [top, bottom], np.nan)


def align_deck(reference, image, marks):
    # The fifth patch includes a loose cable above the conveyor. Replace it
    # with independent measurements of both edges across the width of the belt.
    if image.shape[:2] != (480, 640) or len(marks) != 5:
        raise ValueError("Không đủ mốc cố định trên khung băng.")
    matrix, error = align_rails(cv2.cvtColor(reference, cv2.COLOR_BGR2GRAY),
                                cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), marks[:4],
                                limit=MAX_TAG_SHIFT)
    aligned = cv2.warpPerspective(image, matrix, (640, 480))
    old, new = belt_edges(reference), belt_edges(aligned)
    # Specular glare often hides the lower left edge. The roller and
    # two lower frame anchors already constrain that side of the fit.
    for edge, start, end in ((0, 100, 205), (0, 440, 565), (1, 440, 565)):
        delta = np.abs(old[edge, start:end] - new[edge, start:end])
        if np.mean(delta <= 5) < .65:
            raise ValueError("Hai mép băng không khớp khung chuẩn.")
    return matrix, error


def affine_anchors(ref, gray, marks):
    """Allow different horizontal and vertical scales after the camera tilts."""
    if gray.shape != (480, 640) or len(marks) != 4:
        raise ValueError("Thiếu mốc khung băng.")
    expected = np.float64(marks)
    matrix = np.eye(3)
    warped = gray
    for radius in (MAX_TAG_SHIFT + 4, 6):
        if radius > 6:
            # Reduce sensitivity to local scale changes in the coarse search.
            observed = rail_matches(cv2.GaussianBlur(ref, (0, 0), 1.25),
                                    cv2.GaussianBlur(warped, (0, 0), 1.25), marks, radius)
        else:
            observed = rail_matches(ref, warped, marks, radius)
        design = np.column_stack((observed, np.ones(4)))
        fit, _, rank, _ = np.linalg.lstsq(design, expected, rcond=None)
        if rank != 3:
            raise ValueError("Các mốc khung băng thẳng hàng.")
        matrix = np.vstack((fit.T, [0., 0., 1.])) @ matrix
        validate(matrix, gray.shape, MAX_TAG_SHIFT)
        warped = cv2.warpPerspective(gray, matrix, gray.shape[::-1])
    measured = rail_matches(ref, warped, marks, 6)
    error = float(np.linalg.norm(measured - expected, axis=1).max())
    if error > MAX_ERROR:
        raise ValueError("Sai số mốc khung băng vượt 2 px.")
    return matrix, error


def align_tilted_deck(reference, image, marks):
    if len(marks) != 5:
        raise ValueError("Thiếu mốc cố định.")
    matrix, error = affine_anchors(cv2.cvtColor(reference, cv2.COLOR_BGR2GRAY),
                                   cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), marks[:4])
    aligned = cv2.warpPerspective(image, matrix, (640, 480))
    delta = belt_edges(reference) - belt_edges(aligned)
    # The top colour boundary can shift with focus. Require the same signed
    # displacement on both sides, plus independent support on the lower edge.
    offsets = []
    for strip in (delta[0, 100:205], delta[0, 440:565]):
        if np.mean(np.isfinite(strip)) < .75:
            raise ValueError("Không thấy đủ mép trên.")
        offset = np.nanmedian(strip)
        if abs(offset) > 8 or np.mean(np.abs(strip - offset) <= 3) < .65:
            raise ValueError("Mép trên không ổn định.")
        offsets.append(offset)
    if abs(offsets[0]-offsets[1]) > 3 or np.mean(np.abs(delta[1, 440:565]) <= 5) < .65:
        raise ValueError("Hai mép băng không nhất quán.")
    return matrix, error


def lift_view(reference, image, initial):
    """Observation only. During lifting the gripper can obscure a green edge.
    Re-measure all four fixed anchors and require agreement with the pre-grasp
    registration. Never derive a new target or confirm a successful pick from this fallback.
    """
    if initial.get("method") not in ("deck", "affine") or initial.get("registered") or initial.get("ids"):
        return None
    try:
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        ref = cv2.imdecode(np.frombuffer(reference["jpeg"], np.uint8), cv2.IMREAD_GRAYSCALE)
        marks = json.loads(reference["marks"])[:4]
        if initial["method"] == "affine":
            matrix, error = affine_anchors(ref, gray, marks)
        else:
            matrix, error = align_rails(ref, gray, marks, limit=MAX_TAG_SHIFT)
        grid = probes(gray.shape)
        delta = project(matrix, grid) - project(np.asarray(initial["matrix"]), grid)
        if np.linalg.norm(delta, axis=1).max() > MAX_ERROR:
            return None
        return dict(state="ok", matrix=matrix, drift=validate(matrix, gray.shape, MAX_TAG_SHIFT), error=error)
    except (ValueError, cv2.error, np.linalg.LinAlgError):
        return None


def check_view(reference, uid, image):
    if reference is None:
        return {"state": "unset", "message": "Bộ mẫu chưa có khung chuẩn."}
    if image is None or not same_camera_model(uid, reference["camera"]) or image.shape[1::-1] != (reference["width"], reference["height"]):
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
            try:
                matrix, error = align_rails(ref, gray, marks)
                method, label = "rails", "5 mốc tự nhiên"
            except ValueError:
                color = cv2.imdecode(np.frombuffer(reference["jpeg"], np.uint8), cv2.IMREAD_COLOR)
                try:
                    matrix, error = align_deck(color, image, marks)
                    method, label = "deck", "Khung và hai mép băng"
                except ValueError:
                    try:
                        matrix, error = align_tilted_deck(color, image, marks)
                    except ValueError as exc:
                        raise ValueError("Chưa khớp khung băng. Giữ rõ con lăn trái, thanh dưới và hai mép xanh.") from exc
                    method, label = "affine", "Bù góc camera theo 4 mốc và hai mép băng"
            if registered:
                for i, box in found.items():
                    if np.linalg.norm(project(matrix, box)-saved[i], axis=1).max() > 3:
                        raise ValueError("Mã còn thấy không khớp với khung băng.")
            elif len(found) == 4:
                info["candidate"] = project(matrix, ordered_boxes(found, gray.shape)).tolist()
        drift = validate(matrix, gray.shape, MAX_RAIL_SHIFT if method == "rails" else MAX_TAG_SHIFT)
        return dict(**info, state="ok", method=method, drift=round(drift, 2),
                    error=round(error, 2), matrix=matrix.tolist(),
                    message=f"{label} · bù {drift:.1f} px · sai số mốc {error:.1f} px")
    except (ValueError, cv2.error, np.linalg.LinAlgError) as exc:
        return dict(**info, state="blocked", message=str(exc) if isinstance(exc, ValueError)
                    else "Không xác minh được khung camera.")
