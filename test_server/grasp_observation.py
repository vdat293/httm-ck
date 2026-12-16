"""Markerless observations of this gripper and purple cylinder, never servo commands."""
from __future__ import annotations

import cv2
import numpy as np


def _pins(gray, span):
    """Separate the hollow pivot from the reflective screw by their radial profiles."""
    candidates = cv2.HoughCircles(
        cv2.GaussianBlur(gray, (5, 5), 1.3), cv2.HOUGH_GRADIENT, 1, max(12, .1*span),
        param1=65, param2=14, minRadius=max(4, round(.035*span)),
        maxRadius=max(6, round(.09*span)),
    )
    if candidates is None:
        return [], []
    angles = np.arange(40) * (np.pi/20)
    rays = np.column_stack((np.cos(angles), np.sin(angles)))
    hollow, solid = [], []
    # Hough can return either the inner or outer edge of the hollow pivot.
    # Locate its brightest ring independently, relative to the cylinder size.
    radii = span * np.r_[.022, np.linspace(.035, .078, 9), .098]
    offsets = radii[:, None, None] * rays
    for x, y, _ in candidates[0]:
        if min(x, y, gray.shape[1]-1-x, gray.shape[0]-1-y) < radii[-1]:
            continue
        ring = np.rint([x,y] + offsets).astype(int)
        profile = np.median(gray[ring[:,:,1],ring[:,:,0]], axis=1)
        core, housing = profile[0], profile[-1]
        peak = int(np.argmax(profile[1:-1])) + 1
        if housing > 120 or profile[peak]-housing < 43:
            continue
        if profile[peak]-core > 50 and core < 110:
            hollow.append(np.array([x,y]))
        elif core-housing > 42:
            solid.append(np.array([x,y]))
    return hollow, solid


def _same_upper_cylinder(image, before, body, foreground):
    """A sliver of the cap may leave the VGA frame. Require the same label
    and the entire curved lower rim in the unobstructed and open-jaw views.
    """
    if before is None or image.shape != (480, 640, 3) or before.shape != image.shape:
        return False
    x, y, w, h = cv2.boundingRect(body)
    bottom = y + h
    if not (y < 3 and 140 <= w <= 175 and 160 <= bottom <= 192 and x >= 6 and x+w < 634):
        return False
    mask = np.zeros(image.shape[:2], np.uint8)
    cv2.drawContours(mask, [body], -1, 255, -1)
    mask &= foreground
    if cv2.countNonZero(mask[:3]) > 3 * 40:
        return False
    original = cv2.inRange(cv2.cvtColor(before, cv2.COLOR_BGR2HSV), (105,55,40), (148,255,255))
    original = cv2.morphologyEx(original, cv2.MORPH_OPEN, np.ones((5,5), np.uint8))
    bodies = [c for c in cv2.findContours(original, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
              if cv2.contourArea(c) > .012*original.size]
    if len(bodies) != 1:
        return False
    bx, by, bw, bh = cv2.boundingRect(bodies[0])
    if (by >= 3 or not 140 <= bw <= 175 or abs(by+bh-bottom) > 3
            or abs(bx+bw/2-x-w/2) > 6 or abs(bw-w) > 10):
        return False
    for depth, low, high in ((10, 60, 105), (30, 105, 145), (45, 120, 155)):
        edges = []
        for region, end in ((original, by+bh), (mask, bottom)):
            row = np.flatnonzero(region[end-depth, x-5:x+w+5])
            if not low <= len(row) <= high or row[-1]-row[0]+1 != len(row):
                return False
            edges.append(row[[0, -1]])
        if np.max(np.abs(edges[0]-edges[1])) > 5:
            return False
    cx = bx + bw//2
    label = cv2.cvtColor(before[10:75, cx-40:cx+40], cv2.COLOR_BGR2GRAY)
    live = cv2.cvtColor(image[6:79, cx-44:cx+44], cv2.COLOR_BGR2GRAY)
    return label.std() >= 35 and cv2.matchTemplate(live, label, cv2.TM_CCOEFF_NORMED).max() >= .85


def measure_open_grip(image, *, before=None):
    """Measure the silhouette in the jaw frame, independent of image translation and roll.

    The apparent cylinder edges and pivots are at different heights. The signed
    offsets describe the image, not millimetres or an absolute closing target.
    """
    if image is None or image.ndim != 3 or image.shape[2] != 3:
        raise ValueError("Không có ảnh trước khi đóng kẹp.")
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (105,55,40), (148,255,255))
    # The lower metal rail reflects a desaturated purple strip into the rim.
    # Only trim that strip on the calibrated 640 x 480 conveyor camera.
    if mask.shape == (480, 640):
        mask[325:][hsv[325:, :, 1] < 85] = 0
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((5,5), np.uint8))
    contours = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)[0]
    bodies = [c for c in contours if cv2.contourArea(c) > .012*mask.size]
    if len(bodies) != 1:
        raise ValueError("Cần nhìn rõ một thân trụ tím.")
    body = bodies[0]
    x,y,w,h = cv2.boundingRect(body)
    if (min(x,y,mask.shape[1]-x-w,mask.shape[0]-y-h) < 3
            and not _same_upper_cylinder(image, before, body, mask)):
        raise ValueError("Thân trụ bị cắt ở mép ảnh.")
    size = max(cv2.minAreaRect(body)[1])
    left, right = _pins(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), size)
    pairs = []
    for a in left:
        for b in right:
            span = np.linalg.norm(b-a)
            if not 1.13*size < span < 2.1*size:
                continue
            axis = (b-a)/span
            basis = np.array([axis, [-axis[1],axis[0]]])
            projected = (body[:,0,:] - (a+b)/2) @ basis.T
            low, high = np.percentile(projected, [2,98], axis=0)
            mid = (low+high)/2
            if not (.4*span < high[0]-low[0] < .94*span and
                    -.5*span < low[0] < 0 < high[0] < .5*span and abs(mid[1]) < .4*span):
                continue
            pairs.append((a,b,span,mid,high[1]))
    if len(pairs) > 1:
        # Both upper linkage screws may enter the frame at the lower rail.
        # Require a matching pair of parallel links behind the two jaw pins.
        def has_links(pair):
            a, b, span, mid, _ = pair
            axis = (b-a)/span
            normal = np.array([-axis[1], axis[0]])
            for u in right:
                for v in right:
                    da, db = (u-a)/span, (v-b)/span
                    if (abs(da @ axis) < .13 and abs(db @ axis) < .13
                            and -.62 < da @ normal < -.36 and -.62 < db @ normal < -.36
                            and abs((da-db) @ normal) < .06 and mid[1] > 0):
                        return True
            return False

        pairs = [pair for pair in pairs if has_links(pair)]
    if len(pairs) != 1:
        raise ValueError("Chưa xác định được duy nhất hai chốt trên má kẹp mở.")
    a,b,span,mid,rim = pairs[0]
    side = float(mid[0])
    toward = "chốt rỗng" if side < 0 else "chốt bạc"
    return dict(pins_px=[a.tolist(), b.tolist()], bottom_px=[x+w/2, y+h], span_px=round(float(span),1),
                lateral_px=round(side,1), lateral_ratio=round(side/float(span),4),
                rim_ratio=round(float(rim/span),4),
                message=(f"Tâm thân trụ trên ảnh lệch {abs(side):.1f} px về phía {toward} "
                         f"so với trung điểm hai chốt ({abs(side/span)*100:.1f}% khoảng cách chốt). "
                         f"Từ đường nối hai chốt đến mép dưới trụ trên ảnh là {rim:.1f} px."))


def stationary_cylinder(grip, raised):
    """Veto a missed lift on this fixed VGA camera. False does not prove a lift."""
    if any(im is None or im.shape != (480, 640, 3) for im in (grip, raised)):
        return False

    def body(image):
        hsv = cv2.cvtColor(image[:355], cv2.COLOR_BGR2HSV)
        mask = cv2.inRange(hsv, (105, 55, 40), (148, 255, 255))
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
        contours = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
        bodies = [c for c in contours if cv2.contourArea(c) >= 5500]
        return cv2.boundingRect(bodies[0]) if len(bodies) == 1 else None

    first, second = body(grip), body(raised)
    if first is None or second is None:
        return False
    x, y, w, h = first
    if not 95 <= w <= 260 or h < 70 or abs(y + h - second[1] - second[3]) > 3:
        return False
    # Match the textured label inside the jaws, allowing a few pixels of jitter.
    # Avoid the housing and the shadows, which move even when the parcel stays.
    left, right = x + w // 4, x + 3 * w // 4
    top, bottom = max(0, y - 32), y + h // 2
    label = cv2.cvtColor(grip[top:bottom, left:right], cv2.COLOR_BGR2GRAY)
    features = cv2.goodFeaturesToTrack(label, 20, .03, 4)
    if label.std() < 35 or features is None or len(features) < 12:
        return False
    region = raised[max(0, top - 3):bottom + 3, left - 3:right + 3]
    scores = cv2.matchTemplate(cv2.cvtColor(region, cv2.COLOR_BGR2GRAY), label, cv2.TM_CCOEFF_NORMED)
    return float(scores.max()) >= .80
