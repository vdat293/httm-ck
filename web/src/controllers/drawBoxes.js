export function drawBoxes(canvas, data, slot, anchors, overlay) {
  const ctx = canvas.getContext("2d");
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  if (anchors) {
    [canvas.width, canvas.height] = data?.size || [640, 480];
    ctx.lineWidth = 3;
    const corners = anchors.conveyor?.corners_px;
    if (corners) {
      ctx.strokeStyle = "#52e2b7";
      ctx.beginPath();
      [corners.top_left, corners.top_right, corners.bottom_right, corners.bottom_left]
        .forEach(([x, y], i) => i ? ctx.lineTo(x, y) : ctx.moveTo(x, y));
      ctx.closePath();
      ctx.stroke();
    }
    anchors.reference_px?.forEach(([x, y], i) => {
      ctx.strokeStyle = "#52e2b7";
      ctx.strokeRect(x - 7, y - 7, 14, 14);
      const delta = anchors.anchors[i];
      if (!delta) return;
      const [a, b] = [x + delta[0], y + delta[1]];
      ctx.strokeStyle = "#ffce77";
      ctx.beginPath();
      ctx.arc(a, b, 5, 0, Math.PI * 2);
      ctx.moveTo(a, b);
      ctx.lineTo(x, y);
      ctx.stroke();
    });
    return;
  }
  const size = overlay?.frame_size || data?.size;
  if (!size) return;
  if (canvas.width !== size[0] || canvas.height !== size[1]) {
    [canvas.width, canvas.height] = size;
  }
  const scans = data?.observing && data.scan_slot === slot ? data.objects : [];
  const shapes = cameraShapes(overlay, scans);
  ctx.save();
  ctx.lineJoin = "round";
  const scale = Math.max(1, Math.min(1.5, canvas.height / (canvas.clientHeight || canvas.height)));
  const occupied = shapes.map(shape => bounds(shape.points));
  for (const { points, color, dashed } of shapes) {
    ctx.beginPath();
    points.forEach(([x, y], i) => i ? ctx.lineTo(x, y) : ctx.moveTo(x, y));
    ctx.closePath();
    ctx.strokeStyle = "#061722dc";
    ctx.lineWidth = 5 * scale;
    ctx.stroke();
    ctx.setLineDash(dashed ? [7 * scale, 4 * scale] : []);
    ctx.strokeStyle = color;
    ctx.lineWidth = 2.8 * scale;
    ctx.stroke();
    ctx.setLineDash([]);
  }
  ctx.font = "700 " + Math.round(15 * scale) + "px system-ui";
  ctx.textBaseline = "middle";
  for (const { points, color, label, qr } of shapes) {
    const [l, t, r, b] = bounds(points);
    const width = Math.min(canvas.width - 4, ctx.measureText(label).width + 18 * scale);
    const height = 27 * scale;
    const sides = [[r + 7, (t+b-height)/2], [l-width-7, (t+b-height)/2]];
    const ends = [[l, t-height-6], [l, b+6]];
    const options = qr ? sides.concat(ends) : ends.concat(sides);
    const positions = options.map(([x, y]) => [
      Math.max(2, Math.min(canvas.width-width-2, x)),
      Math.max(2, Math.min(canvas.height-height-2, y)),
    ]);
    const cost = ([x, y]) => occupied.reduce((sum, rect) => sum + overlap([x, y, x+width, y+height], rect), 0);
    const [x, y] = positions.sort((a, b) => cost(a) - cost(b))[0];
    occupied.push([x, y, x+width, y+height]);
    ctx.fillStyle = "#061722f2";
    ctx.beginPath();
    ctx.roundRect(x, y, width, height, 5);
    ctx.fill();
    ctx.fillStyle = color;
    ctx.fillText(label, x + 9 * scale, y + height / 2, width - 16 * scale);
  }
  ctx.restore();
}

function bounds(points) {
  const xs = points.map(p => p[0]), ys = points.map(p => p[1]);
  return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
}

function overlap([l,t,r,b], [x,y,u,v]) {
  return Math.max(0, Math.min(r,u)-Math.max(l,x)) * Math.max(0, Math.min(b,v)-Math.max(t,y));
}

function polygon(obj) {
  if (obj.obb?.length === 4) return obj.obb;
  if (obj.bbox?.length !== 4) return null;
  const [l,t,r,b] = obj.bbox;
  return [[l,t],[r,t],[r,b],[l,b]];
}

// Identity comes exclusively from the line scanner. A locator never confirms a shipment.
export function cameraShapes(overlay, scans) {
  const shapes = [];
  const [w, h] = overlay?.frame_size || [640, 480];
  function addCode(box) {
    if (!["qr_code", "barcode"].includes(box.class) || box.source === "projected" || box.bbox?.length !== 4) return;
    const [l,t,r,b] = bounds(box.bbox);
    if (box.source === "live_obb" && (r-l)*(b-t) < .0025*w*h) return;
    const qr = box.class === "qr_code";
    shapes.push({ points: box.bbox, qr, color: "#ffcf55", dashed: true, label: qr ? "Vùng QR" : "Vùng mã" });
  }
  for (const obj of overlay?.objects || scans) {
    const points = polygon(obj);
    const boxes = obj.live_code_boxes || [];
    const before = shapes.length;
    boxes.forEach(addCode);
    const hasCode = shapes.length > before;
    if (!points) continue;
    const rect = bounds(points);
    const matches = overlay ? scans.filter(scan => {
      const poly = polygon(scan);
      if (!poly) return false;
      const other = bounds(poly);
      const intersection = overlap(rect, other);
      return intersection > .5 * (overlap(rect, rect) + overlap(other, other) - intersection);
    }) : [obj];
    const scan = matches.length === 1 ? matches[0] : null;
    // Older stations also return low-confidence reflections from the full detector.
    if (obj.candidate == null && obj.confidence < .60 && !scan && !hasCode) continue;
    const locked = scan?.state === "locked";
    const candidate = !scan && (obj.candidate || obj.confidence < .60);
    let label = candidate ? "Vật nghi vấn" : "Kiện hàng";
    if (locked) label = "Đã xác nhận · " + scan.label;
    else if (obj.partial || scan?.state === "partial") label = "Kiện sát mép";
    else if (scan?.state === "damaged") label = "Kiện cần kiểm tra";
    else if (scan?.state === "failed" || scan?.confirm_count) label = "Kiện · " + scan.label;
    else if (hasCode) label += " · Chưa xác nhận mã";
    else label += " · Đang tìm QR";
    shapes.push({ points, label, dashed: !!candidate, color: locked ? "#61ff9a" : "#50e6ff" });
  }
  overlay?.unmatched_live_boxes?.forEach(addCode);
  return shapes;
}
