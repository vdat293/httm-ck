export function drawBoxes(canvas, data, slot) {
  const ctx = canvas.getContext("2d");
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  if (!data?.observing || !data.size || data.scan_slot !== slot) return;
  if (canvas.width !== data.size[0] || canvas.height !== data.size[1]) {
    [canvas.width, canvas.height] = data.size;
  }
  for (const obj of data.objects) {
    if (!obj.obb?.length) continue;
    const color = obj.state === "locked" ? "#54ffd1" : "#ffd070";
    ctx.strokeStyle = color;
    ctx.lineWidth = 2.5;
    ctx.beginPath();
    obj.obb.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));
    ctx.closePath();
    ctx.stroke();
    ctx.font = "bold 14px system-ui";
    const width = Math.min(canvas.width, ctx.measureText(obj.label).width + 20);
    const x = Math.max(0, Math.min(canvas.width - width, Math.min(...obj.obb.map((p) => p[0]))));
    const top = Math.min(...obj.obb.map((p) => p[1]));
    const y = top < 29 ? Math.min(canvas.height - 26, Math.max(...obj.obb.map((p) => p[1])) + 3) : top - 29;
    ctx.fillStyle = "#061722eb";
    ctx.fillRect(x, y, width, 26);
    ctx.fillStyle = color;
    ctx.fillText(obj.label, x + 9, y + 18, width - 16);
  }
}
