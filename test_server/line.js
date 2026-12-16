"use strict";
const $ = (id) => document.getElementById(id);
const camera = $("camera"),
  canvas = $("overlay"),
  ctx = canvas.getContext("2d");
let current = null,
  pending = false,
  checking = false,
  config = null,
  configTimer = 0,
  feed = "",
  commandError = "",
  logKey = "",
  pollId = 0,
  activeReviewId = "",
  submittingReview = false;
const names = {
  READY: "ESP32 sẵn sàng",
  "SORT:READY": "Đã bật Auto. Chờ kiện mới.",
  "SORT:HELD_IR": "IR phát hiện vật. ESP32 đã dừng băng.",
  "SORT:HELD_CAMERA": "Đã dừng băng để xác định vị trí.",
  "LOG:EMERGENCY_STOP": "ESP32 xác nhận dừng.",
};
const zoneNames = { BAC: "Miền Bắc", TRUNG: "Miền Trung", NAM: "Miền Nam", ERROR: "Lỗi QR" };
const methodNames = {
  edge_taught: "Mẫu đã dạy tại mép băng",
  visual_corrected: "Đã chỉnh đế sau khi đo kẹp mở",
  human_approved: "Góc đã duyệt chuẩn",
  rl_policy: "Bộ não RL hiệu chỉnh",
  review_tuned: "Tự chỉnh ±1–2° sau đánh giá",
  miss_tuned: "Tự chỉnh ±1–2° sau gắp hụt",
  verified_history: "Ưu tiên lịch sử thành công",
  affine: "Ước tính ngoài lưới",
  delaunay: "Nội suy tam giác",
  segment: "Nội suy đoạn nối",
  nearest_snap: "Điểm chuẩn gần nhất",
};
async function api(path, method = "GET", body = undefined) {
  const opts = { method, cache: "no-store", signal: AbortSignal.timeout(4500) };
  if (body !== undefined) {
    opts.headers = { "Content-Type": "application/json" };
    opts.body = JSON.stringify(body);
  }
  const r = await fetch("/api/" + path, opts);
  const data = await r.json();
  if (!r.ok || data.ok === false) throw Error(data.detail || data.message || "Thiết bị chưa xác nhận lệnh.");
  return data;
}
function formatDelta(delta) {
  if (!Array.isArray(delta)) return "";
  return delta.map((v, i) => (v ? `S${i} ${v > 0 ? "+" : ""}${v}°` : "")).filter(Boolean).join(", ");
}
function status(id, label, style = "") {
  $(id).textContent = label;
  $(id).className = "status " + style;
}
function stream() {
  const url = "/api/cam/" + camera.value + "/stream";
  if (feed !== url) {
    feed = url;
    $("stream").src = url;
    ctx.clearRect(0, 0, canvas.width, canvas.height);
  }
}
$("stream").onerror = () => {
  feed = "";
  $("offline").hidden = false;
};
function boxes(data) {
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  if (!data.observing || !data.size || data.scan_slot !== Number(camera.value)) return;
  [canvas.width, canvas.height] = data.size;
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
function logs(events) {
  const entries = events.filter((e, i) => {
    if (e.msg === "SORT:DONE") return false;
    const prev = events[i - 1];
    return !prev || prev.msg !== e.msg || e.epoch - prev.epoch > 1;
  });
  const key = entries.at(-1)?.epoch + "-" + entries.length;
  if (key === logKey) return;
  logKey = key;
  const list = $("events");
  const nodes = entries.reverse().map((e) => {
    const item = document.createElement("li"),
      time = document.createElement("time"),
      label = document.createElement("span");
    time.textContent = e.ts;
    label.textContent =
      names[e.msg] ||
      (e.msg.startsWith("SORT:OPEN:") && (e.msg.endsWith(":1") ? "Đang đo lại sau khi chỉnh đế." : "Đã hạ tay. Đang đo khi kẹp mở.")) ||
      (e.msg.startsWith("Connected to ")
        ? "Đã nối ESP32"
        : e.msg.startsWith("Disconnected from ")
          ? "Ngắt kết nối ESP32"
          : e.msg);
    if (e.msg.startsWith("#")) label.className = "parcel";
    else if (e.dir === "ERR" || e.msg.startsWith("ERROR:")) label.className = "error";
    else if (e.dir === "AUTO") label.className = "ok";
    item.append(time, label);
    return item;
  });
  if (!nodes.length) {
    const empty = document.createElement("li");
    empty.textContent = "Chưa có sự kiện.";
    nodes.push(empty);
  }
  list.replaceChildren(...nodes);
}
function renderReviewGate(d) {
  const gate = $("reviewGate");
  const rev = d?.pick_state === "awaiting_review" ? d.pending_review : null;
  if (!rev) {
    gate.hidden = true;
    activeReviewId = "";
    return;
  }
  gate.hidden = false;
  $("rateGood").disabled = submittingReview;
  $("rateTune").disabled = submittingReview;
  if (activeReviewId === rev.attempt_id) return;
  activeReviewId = rev.attempt_id;
  const hasPhoto = rev.photo_stage === "preclose" && rev.photos.includes("confirm");
  gate.classList.toggle("no-photo", !hasPhoto);
  $("reviewPhotoLink").hidden = !hasPhoto;
  if (hasPhoto) {
    const imgUrl = "/api/train-tay/history/" + encodeURIComponent(rev.attempt_id) + "/image?kind=confirm";
    $("reviewPhoto").src = imgUrl;
    $("reviewPhotoLink").href = imgUrl;
  } else {
    $("reviewPhoto").removeAttribute("src");
  }
  $("reviewZone").textContent = (zoneNames[rev.zone] || rev.zone || "") + " · (" + rev.center.join(", ") + " px)";
  const adj = formatDelta(rev.adjustment);
  const mText = (methodNames[rev.method] || rev.method || "") + (adj ? " (" + adj + ")" : "");
  $("reviewMethod").hidden = !mText;
  $("reviewMethod").textContent = mText;
  const infoLines = [
    ...(rev.visual_checks || []).map((v) => v.reason),
    hasPhoto ? "Ảnh khi tay đã hạ, ngay trước khi đóng kẹp." : "Không có ảnh đúng thời điểm trước khi đóng kẹp.",
    "Gắp: " + rev.pose.join("° ") + "°  |  Nâng: " + rev.above_pose.join("° ") + "°",
  ];
  if (rev.base_pose && adj)
    infoLines.push("Nội suy gốc: " + rev.base_pose.join("° ") + "° · Hiệu chỉnh: " + adj);
  infoLines.push(
    "Chọn Tốt để lưu mẫu chuẩn, hoặc Chưa tốt (còn lệch) để bộ não tự hiệu chỉnh ±1–2° và không dùng lại nội suy cũ.",
  );
  $("reviewInfo").textContent = infoLines.join("\n");
  if (hasPhoto) {
    api("train-tay/history/" + encodeURIComponent(rev.attempt_id) + "/alignment")
      .then((result) => {
        if (activeReviewId === rev.attempt_id)
          $("reviewInfo").textContent = [result.message, ...infoLines].join("\n");
      })
      .catch(() => {}); // Reviewing the photo remains available offline.
  }
  for (let i = 0; i < 4; i++) $("rd" + i).value = "0";
  $("reviewNote").value = "";
  $("reviewExtras").open = false;
}
function render() {
  const d = current,
    active = d?.mode,
    awaiting = d?.pick_state === "awaiting_review";
  if (active) {
    camera.value = String(d.slot);
  }
  const cam = d?.cameras[camera.value];
  const reason = !d
    ? "Mất kết nối máy chủ."
    : !cam?.active
      ? "Camera chưa có ảnh."
      : d.testing
        ? "Đang chạy thử tay."
        : !d.online
          ? "ESP32 chưa kết nối."
          : d.belt !== "STOPPED"
            ? "Dừng băng trước khi chạy Auto."
            : !config?.ready
              ? config?.message || "Đang kiểm tra cấu hình…"
              : "";
  $("toggle").disabled = pending || !d || (!active && !!reason);
  $("toggle").classList.toggle("running", !!active);
  $("action").textContent = pending ? "Đang xử lý…" : active ? "Dừng Auto" : "Bật Auto";
  $("actionIcon").setAttribute("d", active ? "M3 3H17V17H3Z" : "M4 2 L18 10 4 18Z");
  camera.disabled = pending || !!active;
  if (!active && !submittingReview && $("reviewFeedback").textContent.includes("chạy")) {
    $("reviewFeedback").hidden = true;
  }
  $("reason").textContent = commandError || reason;
  $("notice").hidden = !commandError && (!!active || !reason);
  $("setupLink").hidden = !d || !!commandError;
  const blocked = reason.startsWith("IR đang bị chắn") || reason.includes("kẹp mở");
  $("setupLink").textContent = blocked
    ? "Xem điểm gắp →"
    : cam?.active
      ? "Thiết lập gắp thả →"
      : "Thiết lập camera →";
  $("setupLink").href = blocked ? "/teach" : cam?.active ? "/console#sampleTest" : "/console";
  status("online", d?.online ? "ESP32 đã nối" : "ESP32 ngoại tuyến", d?.online ? "ok" : "warn");
  status(
    "state",
    !d
      ? "Mất kết nối"
      : awaiting
        ? "Chờ đánh giá lần gắp"
        : active && d.pick_state === "locating"
          ? "Đang xác định vị trí gắp"
          : active && d.pick_state === "picking"
            ? "Đang gắp và kiểm tra"
            : active && d.pick_state === "waiting"
              ? "Chờ kiện tiếp theo"
              : active
                ? "Auto đang chạy"
                : reason
                  ? "Chưa sẵn sàng"
                  : "Sẵn sàng",
    awaiting ? "warn" : active ? "ok" : reason ? "warn" : "",
  );
  renderReviewGate(d);
  status("camState", cam?.active ? "Trực tiếp" : "Mất hình", cam?.active ? "ok" : "warn");
  $("fps").textContent = cam?.active ? Math.round(cam.fps) + " FPS" : "";
  $("offline").hidden = !!cam?.active;
  $("screen").hidden = !cam?.active;
  if (!d) return;
  if (cam?.active) stream();
  $("rpm").textContent = !d.online
    ? ""
    : d.belt === "STOPPED"
      ? "Băng đã dừng"
      : d.belt === "RUNNING"
        ? d.rpm.toFixed(1) + " RPM"
        : "Chờ băng";
  $("counter").textContent = d.scan_count + " mã · " + d.pick_count + " chu trình";
  $("message").textContent = active
    ? d.message
    : d.fault || config?.message || config?.description || "QR tự đọc khi camera có hình.";
  boxes(d);
  logs(d.events);
}
async function readiness() {
  if (checking || current?.mode) return;
  const slot = camera.value;
  checking = true;
  try {
    const result = await api("line/readiness?slot=" + slot);
    if (slot === camera.value) config = result;
  } catch (e) {
    config = { ready: false, message: e.message };
  } finally {
    checking = false;
    configTimer = Date.now() + (config?.ready ? 1800 : 800);
    render();
  }
}
async function poll() {
  const id = ++pollId;
  try {
    const data = await api("line/status");
    if (id !== pollId) return;
    current = data;
    const slot = data.mode ? data.slot : Number(camera.value);
    if (data.cameras[slot]?.active && (!data.observing || data.scan_slot !== slot)) {
      try {
        await api("line/observe?slot=" + slot, "POST");
      } catch (e) {
        $("message").textContent = e.message;
      }
    }
  } catch {
    if (id !== pollId) return;
    current = null;
    feed = "";
    $("message").textContent = "Không nhận được trạng thái mới.";
    $("rpm").textContent = "";
  }
  render();
  if (Date.now() > configTimer && current?.cameras[camera.value]?.active) readiness();
}
camera.onchange = () => {
  commandError = "";
  config = null;
  configTimer = 0;
  render();
  readiness();
};
$("toggle").onclick = async () => {
  if (pending || !current) return;
  const active = current.mode;
  pending = true;
  commandError = "";
  $("estopMsg").textContent = "";
  render();
  try {
    await api(active ? "line/stop" : "line/start?slot=" + camera.value, "POST");
  } catch (e) {
    commandError = e.message;
  } finally {
    pending = false;
    await poll();
  }
};
async function submitReview(rating) {
  if (submittingReview) return;
  submittingReview = true;
  commandError = "";
  $("reviewFeedback").hidden = true;
  render();
  try {
    const delta =
      rating === "needs_tune"
        ? [0, 1, 2, 3].map((i) => Number($("rd" + i).value) || 0)
        : null;
    const note = $("reviewNote").value.trim();
    const res = await api("line/review-continue", "POST", {
      attempt_id: activeReviewId,
      rating,
      delta: delta && delta.some(Boolean) ? delta : null,
      note,
    });
    const next = res.next_prediction;
    const adj = next ? formatDelta(next.adjustment) : "";
    $("reviewFeedback").textContent =
      rating === "good"
        ? "✓ Đã lưu đánh giá TỐT vào bộ não và tiếp tục chạy Auto."
        : "↻ Đã đánh dấu CHƯA TỐT — lần sau sẽ tự hiệu chỉnh" +
          (next ? ` (dự kiến ${next.pose.join("° ")}°${adj ? " · " + adj : ""})` : " ±1–2°") +
          " và đang chạy tiếp Auto.";
    $("reviewFeedback").hidden = false;
  } catch (e) {
    commandError = e.message;
  } finally {
    submittingReview = false;
    await poll();
  }
}
$("rateGood").onclick = () => submitReview("good");
$("rateTune").onclick = () => submitReview("needs_tune");
$("exportBtn").onclick = async () => {
  $("exportBtn").disabled = true;
  commandError = "";
  try {
    const res = await api("train-tay/report-profile/save?slot=" + camera.value, "POST");
    const s = res.profile.summary;
    const warn = s.warnings?.length ? " · " + s.warnings.join(" ") : " · Sẵn sàng đưa lên server thật!";
    $("reviewFeedback").textContent =
      `Đã lưu model báo cáo (${s.approved_points}/${s.total_points} điểm chuẩn, ${s.reviews.good || 0} lượt Tốt)${warn}`;
    $("reviewFeedback").hidden = false;
    const blob = new Blob([JSON.stringify(res.profile, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "report_profile.json";
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (e) {
    commandError = e.message;
  } finally {
    $("exportBtn").disabled = false;
    render();
  }
};
$("stop").onclick = async () => {
  $("estopMsg").textContent = "Đang gửi lệnh dừng khẩn cấp…";
  try {
    await api("system/estop", "POST");
    $("estopMsg").textContent = "Đã gửi lệnh dừng khẩn cấp.";
  } catch {
    $("estopMsg").textContent = "Không xác nhận được lệnh dừng. Kiểm tra thiết bị ngay.";
  }
  await poll();
};
async function loop() {
  await poll();
  setTimeout(loop, document.hidden ? 1600 : 180);
}
loop();
