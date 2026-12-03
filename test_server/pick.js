(() => {
  const el = id => document.getElementById(id);
  const frame = el("pickFrame");
  const image = el("pickImage");
  const canvas = el("pickCanvas");
  const width = el("pickWidth");
  const depth = el("pickDepth");
  const light = el("pickLight");
  const poseName = el("pickPoseName");
  const poseStatus = el("pickPoseStatus");
  const notice = el("pickNotice");
  const liveCanvas = el("cam0ObjectOverlay");
  const liveStatus = el("cam0ObjectStatus");
  const trialButtons = document.querySelectorAll("[data-camera-trial]");
  const labels = new Map([
    ["transit", "Điểm trung chuyển · kẹp mở"],
    ["closed", "Góc kẹp đóng"],
  ]);
  [[0, "Góc 1"], [1, "Góc 2"], [2, "Góc 3"], [3, "Góc 4"],
   ["BAC", "Khay Bắc"], ["TRUNG", "Khay Trung"], ["NAM", "Khay Nam"], ["ERROR", "Khay lỗi"]]
    .forEach(([key, label]) => {
      const prefix = typeof key === "number" ? "pick_" + key : key;
      labels.set(prefix + "_above", label + " · điểm phía trên");
      labels.set(prefix + "_down", label + " · điểm hạ xuống");
    });
  for (const [value, label] of labels) poseName.add(new Option(label, value));

  const errors = {
    size_changed: "Độ phân giải đã đổi. Chụp lại ảnh nền và chọn lại các góc.",
    empty: "Không thấy vật trong vùng gắp.",
    multiple: "Thấy nhiều vật trong vùng gắp.",
    edge: "Vật chạm mép vùng gắp.",
    no_top: "Không xác định được một mặt nắp sáng.",
    no_background: "Chụp ảnh băng chuyền trống để bật nhận diện vật thể.",
    scene_changed: "Ảnh đã thay đổi nhiều. Chụp lại nền trống nếu camera hoặc ánh sáng đã đổi.",
    partial: "Vật đang ở mép ảnh · chờ thấy trọn vật.",
  };
  let draft = { points: [], poses: {} };
  let points = [];
  let marking = false;
  let loaded = false;
  let dirty = false;
  let busy = false;
  let active = false;
  let live;

  async function request(url, method = "GET", body) {
    const response = await fetch(url, {
      method, cache: "no-store",
      ...(body ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {}),
    });
    const data = await response.json();
    if (!response.ok) {
      const detail = Array.isArray(data.detail) ? data.detail[0]?.msg : data.detail;
      throw new Error(detail || "Máy chủ trả lỗi HTTP " + response.status);
    }
    return data;
  }

  function showNotice(message, error = false) {
    notice.textContent = message;
    notice.classList.toggle("error", error);
  }

  function updateControls() {
    for (const id of ["pickStart", "pickBackground", "pickMark", "pickTeach", "pickSave"]) {
      el(id).disabled = !loaded || busy || active;
    }
    el("pickPreview").disabled = !loaded || busy;
    document.querySelectorAll("[data-pick-manual]").forEach(control => { control.disabled = active; });
    trialButtons.forEach(button => { button.disabled = !loaded || busy || active; });
    const angles = draft.poses[poseName.value];
    poseStatus.textContent = angles
      ? (poseName.value === "closed" ? angles[5] + "°" : angles.join("°, ") + "°")
      : "Chưa dạy";
    poseStatus.textContent += " · " + Object.keys(draft.poses).length + "/" + labels.size + " mục";
    for (const option of poseName.options) {
      option.textContent = (draft.poses[option.value] ? "✓ " : "") + labels.get(option.value);
    }
  }

  async function run(action) {
    if (busy) return;
    busy = true;
    updateControls();
    try {
      await action();
    } catch (error) {
      showNotice(error.message, true);
    } finally {
      busy = false;
      updateControls();
    }
  }

  function draw(target) {
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    const scale = canvas.width / 640;
    function line(vertices, color, close) {
      if (!vertices?.length) return;
      ctx.beginPath();
      ctx.moveTo(...vertices[0]);
      vertices.slice(1).forEach(point => ctx.lineTo(...point));
      if (close) ctx.closePath();
      ctx.strokeStyle = color;
      ctx.lineWidth = 2.5 * scale;
      ctx.stroke();
    }

    line(points, "#38bdf8", points.length === 4);
    ctx.font = "bold " + Math.round(15 * scale) + "px system-ui";
    points.forEach(([x, y], i) => {
      ctx.fillStyle = "#38bdf8";
      ctx.beginPath();
      ctx.arc(x, y, 5 * scale, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillText(String(i + 1), x + 7 * scale, y - 5 * scale);
    });
    if (target?.status === "partial" && target.bbox) {
      const [left, top, right, bottom] = target.bbox;
      ctx.setLineDash([7 * scale, 5 * scale]);
      line([[left, top], [right, top], [right, bottom], [left, bottom]], "#facc15", true);
      ctx.setLineDash([]);
    }
    if (target?.status !== "located") return;
    const [x, y] = target.center_px;
    const tick = 10 * scale;
    const box = target.bbox;
    line(box ? [[box[0], box[1]], [box[2], box[1]], [box[2], box[3]], [box[0], box[3]]]
             : target.outline, "#4ade80", true);
    line([[x - tick, y], [x + tick, y]], "#facc15", false);
    line([[x, y - tick], [x, y + tick]], "#facc15", false);
  }

  async function showFrame(snapshot, target, markingFrame = false) {
    marking = markingFrame;
    frame.dataset.marking = String(marking);
    [canvas.width, canvas.height] = snapshot.frame_size;
    image.src = "data:image/jpeg;base64," + snapshot.jpeg;
    await image.decode();
    frame.hidden = false;
    draw(target);
  }

  function sameCamera(snapshot) {
    return snapshot.camera_uid === draft.camera_uid &&
      snapshot.frame_size.every((size, index) => size === draft.frame_size[index]);
  }

  function requireSaved() {
    if (dirty || marking) throw new Error("Hoàn tất và lưu hiệu chuẩn trước.");
  }

  el("pickBackground").onclick = () => run(async () => {
    const snapshot = await request("/api/pick/background", "POST", {
      points: draft.points.length === 4 ? draft.points : null,
    });
    if (draft.camera_uid && !sameCamera(snapshot)) {
      draft.points = [];
      for (const key of Object.keys(draft.poses)) {
        if (key.startsWith("pick_")) delete draft.poses[key];
      }
    }
    draft.camera_uid = snapshot.camera_uid;
    draft.frame_size = snapshot.frame_size;
    draft.background = snapshot.jpeg;
    points = draft.points;
    dirty = true;
    await showFrame(snapshot);
    showNotice("Đã chụp nền trống. Nếu đổi góc máy, chọn lại 4 góc và dạy lại tư thế gắp ở từng góc.");
  });

  el("pickMark").onclick = () => run(async () => {
    if (!draft.background) throw new Error("Chụp nền trống trước.");
    const markFrame = await request("/api/pick/frame");
    if (!sameCamera(markFrame)) throw new Error("Camera đã đổi. Chụp lại nền trống trước.");
    points = [];
    await showFrame(markFrame, undefined, true);
    showNotice("Chọn góc 1 (gốc tọa độ) trên ảnh.");
  });

  canvas.onclick = event => {
    if (!marking || active || busy) return;
    const rect = canvas.getBoundingClientRect();
    const u = (event.clientX - rect.left) * canvas.width / rect.width;
    const v = (event.clientY - rect.top) * canvas.height / rect.height;
    points.push([u, v]);
    draw();
    if (points.length < 4) {
      showNotice("Chọn góc " + (points.length + 1) + " trên ảnh.");
      return;
    }
    marking = false;
    frame.dataset.marking = "false";
    draft.points = points;
    dirty = true;
    for (const key of Object.keys(draft.poses)) {
      if (key.startsWith("pick_")) delete draft.poses[key];
    }
    updateControls();
    showNotice("Đã chọn 4 góc. Nhập khoảng cách thực và dạy tư thế gắp tại các góc.");
  };

  poseName.onchange = updateControls;
  width.oninput = depth.oninput = light.onchange = () => { dirty = true; };

  el("pickTeach").onclick = () => run(async () => {
    const name = poseName.value;
    const data = await request("/api/pick/pose", "POST");
    draft.poses[name] = data.pose;
    dirty = true;
    showNotice("Đã đọc " + labels.get(name).toLowerCase() + ". Lưu hiệu chuẩn để giữ tư thế.");
  });

  el("pickSave").onclick = () => run(async () => {
    if (!draft.background || marking || draft.points.length !== 4 || !(+width.value > 0 && +depth.value > 0)) {
      throw new Error("Cần ảnh nền, đủ 4 góc và kích thước X/Y lớn hơn 0.");
    }
    const setup = { ...draft, width_mm: +width.value, depth_mm: +depth.value, light_top: light.checked };
    const result = await request("/api/pick/setup", "POST", setup);
    draft = setup;
    dirty = false;
    showNotice(result.motion_problem ? "Đã lưu hiệu chuẩn. " + result.motion_problem : "Đã lưu hiệu chuẩn và đủ tư thế.");
  });

  el("pickPreview").onclick = () => run(async () => {
    requireSaved();
    const snapshot = await request("/api/pick/frame?locate=true");
    points = draft.points;
    const { target } = snapshot;
    await showFrame(snapshot, target);
    if (target.status !== "located") {
      showNotice(errors[target.status] || "Chưa xác định được vật.", true);
      return;
    }
    if (target.xy_mm) {
      const [x, y] = target.xy_mm.map(value => value.toFixed(1));
      showNotice("Tâm gắp X " + x + " mm, Y " + y + " mm · Khay " + target.zone);
    } else {
      const [x, y] = target.center_px.map(Math.round);
      showNotice("Tâm vật X " + x + " px, Y " + y + " px. Hiệu chuẩn để đổi sang mm.");
    }
  });

  trialButtons.forEach(button => {
    button.onclick = () => run(async () => {
      const status = await request("/api/pick/camera-trial", "POST");
      window.updatePickStatus(status);
      showNotice(status.message);
    });
  });

  el("pickStart").onclick = () => run(async () => {
    requireSaved();
    window.updatePickStatus(await request("/api/pick/start", "POST"));
    showNotice("");
  });

  window.updatePickStatus = status => {
    if (!status) return;
    active = status.active;
    el("pickStatus").textContent = status.message;
    if (status.target) {
      const [x, y] = status.target.xy_mm.map(value => value.toFixed(1));
      el("pickStatus").textContent += " Tâm gắp X " + x + " mm, Y " + y + " mm · Khay " + status.target.zone + ".";
    }
    updateControls();
  };

  function drawLive() {
    const width = liveCanvas.clientWidth;
    const height = liveCanvas.clientHeight;
    const ratio = window.devicePixelRatio || 1;
    liveCanvas.width = Math.round(width * ratio);
    liveCanvas.height = Math.round(height * ratio);
    const target = live?.target;
    if (!target?.bbox) return;
    const [frameWidth, frameHeight] = live.frame_size;
    const scale = Math.min(width / frameWidth, height / frameHeight);
    const x = (width - frameWidth * scale) / 2;
    const y = (height - frameHeight * scale) / 2;
    const [left, top, right, bottom] = target.bbox;
    const ctx = liveCanvas.getContext("2d");
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.lineWidth = 3;
    ctx.strokeStyle = target.status === "partial" ? "#facc15" : "#4ade80";
    if (target.status === "partial") ctx.setLineDash([7, 5]);
    ctx.strokeRect(x + left * scale, y + top * scale, (right - left) * scale, (bottom - top) * scale);
    if (target.status !== "located") return;
    const [u, v] = target.center_px;
    ctx.strokeStyle = "#facc15";
    const centerX = x + u * scale;
    const centerY = y + v * scale;
    ctx.beginPath();
    ctx.moveTo(centerX - 7, centerY);
    ctx.lineTo(centerX + 7, centerY);
    ctx.moveTo(centerX, centerY - 7);
    ctx.lineTo(centerX, centerY + 7);
    ctx.stroke();
  }

  async function refreshLive() {
    try {
      if (document.hidden) return;
      const query = live?.frame_time ? "?after=" + live.frame_time : "";
      const data = await request("/api/pick/live" + query);
      if (data.status === "unchanged") return;
      live = data.status === "ready" ? data : null;
      const target = live?.target;
      if (target?.status === "located") {
        const [x, y] = target.center_px.map(Math.round);
        liveStatus.textContent = `Đã thấy trọn vật · tâm ảnh (${x}, ${y}) px`;
      } else {
        liveStatus.textContent = target ? errors[target.status] : "Camera 1 chưa có ảnh mới.";
      }
      drawLive();
    } catch {
      live = null;
      drawLive();
      liveStatus.textContent = "Máy chủ định vị chưa phản hồi.";
    } finally {
      window.setTimeout(refreshLive, 180);
    }
  }

  new ResizeObserver(drawLive).observe(liveCanvas);
  refreshLive();

  run(async () => {
    try {
      const saved = await request("/api/pick/setup");
      if (saved) {
        draft = saved;
        width.value = draft.width_mm;
        depth.value = draft.depth_mm;
        light.checked = draft.light_top;
      }
    } finally {
      loaded = true;
    }
  });
})();
