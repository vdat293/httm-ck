(() => {
  const el = id => document.getElementById(id);
  const frame = el("pickFrame");
  const image = el("pickImage");
  const canvas = el("pickCanvas");
  const width = el("pickWidth");
  const depth = el("pickDepth");
  const light = el("pickLight");
  const notice = el("pickNotice");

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
  let draft = { points: [] };
  let points = [];
  let marking = false;
  let loaded = false;
  let dirty = false;
  let busy = false;
  let camera = null;
  let hardware = {};
  let summary = null;
  let summaryPending = false;
  let cursor = null;
  const markNames = ["gốc (0, 0)", "góc +X (cạnh chiều rộng)", "góc đối diện (X, Y)", "góc +Y (cạnh chiều sâu)"];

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
    const online = loaded && camera?.active;
    const draftMatches = draft.camera_uid === camera?.uid;
    const background = summary?.camera_uid === camera?.uid && summary?.background_frame_size;
    const sameDevice = camera?.uid && summary?.calibration_camera_uid === camera.uid;
    const wrongSize = background && summary?.calibration_frame_size?.some((size, axis) => size !== background[axis]);
    const calibrated = sameDevice && !wrongSize;
    const waitingBelt = hardware.connected && hardware.belt_state !== "STOPPED";
    const hasSize = width.valueAsNumber > 0 && depth.valueAsNumber > 0;
    el("pickBackground").disabled = !online || busy || marking || waitingBelt;
    el("pickMark").disabled = !online || busy || marking || !draftMatches || !draft.background;
    el("pickSave").disabled = !online || busy || marking || !draftMatches || draft.points.length !== 4 || !hasSize;
    el("pickPreview").disabled = !online || busy || marking || !(background || (calibrated && !dirty));
    el("pickCancelMark").hidden = !marking;
    canvas.tabIndex = marking ? 0 : -1;
    setText("readyPick", calibrated ? "Đã lưu 4 mốc mm" : sameDevice && wrongSize ? "Cần chọn lại mốc · ảnh đổi cỡ"
      : summary?.calibration_camera_uid ? "Mốc mm thuộc camera khác" : summary ? "Chưa hiệu chuẩn" : "Chờ cấu hình", calibrated ? "ok" : "warn");
    setText("pickGate", !loaded ? "Đang tải cấu hình định vị." : !online ? "Bật Camera 1 và chờ có hình."
      : busy ? "Đang xử lý ảnh." : marking ? "Chọn đủ bốn mốc trên ảnh hoặc hủy lượt chọn."
      : waitingBelt ? "Dừng băng chuyền để chụp nền trống."
      : background || (calibrated && !dirty) ? "Có nền để thử định vị." : "Chụp nền trống để bật thử định vị.");
    setText("pickMarkStatus", marking ? "Đang chọn mốc " + (points.length + 1) + "/4 · " +
      markNames[points.length] + ". Bấm trên ảnh hoặc dùng phím mũi tên và Enter."
      : !online ? "Cần Camera 1 online." : !draftMatches || !draft.background ? "Chụp nền của Camera 1 trước khi chọn mốc."
      : "Chọn các góc theo thứ tự trên sơ đồ.");
    setText("pickSaveStatus", !online ? "Cần Camera 1 online."
      : marking || !draftMatches || draft.points.length !== 4 ? "Chọn đủ 4 mốc."
      : !hasSize ? "Nhập chiều rộng và chiều sâu lớn hơn 0."
      : dirty ? "Có thay đổi chờ lưu." : "");
  }

  function showResult(target) {
    const located = target?.status === "located";
    const coordinates = (point, decimals, unit) => point ? "(" + point.map(value => value.toFixed(decimals)).join(", ") + ") " + unit : "—";
    setText("pickResultStatus", !target ? "Chưa thử định vị" : located ? "Đã tìm thấy một vật" : errors[target.status] || "Chưa xác định được vật.", located ? "ok" : target ? "warn" : "");
    setText("pickResultPixels", coordinates(target?.center_px, 0, "px"));
    setText("pickResultMm", coordinates(target?.xy_mm, 1, "mm"));
    const zone = el("pickResultZone");
    if (target?.zone) setZoneBadge(zone, target.zone);
    else {
      zone.className = "";
      zone.textContent = "—";
    }
  }

  async function refreshSummary() {
    if (summaryPending) return;
    summaryPending = true;
    try {
      summary = await request("/api/pick/setup?summary=true");
    } catch {
      summary = null;
    } finally {
      summaryPending = false;
      updateControls();
      window.updateSampleVision?.(camera, summary);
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
    if (marking && cursor) {
      const [x, y] = cursor;
      const span = 10 * scale;
      line([[x - span, y], [x + span, y]], "#facc15", false);
      line([[x, y - span], [x, y + span]], "#facc15", false);
    }
    if (["partial", "edge"].includes(target?.status) && target.bbox) {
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
    [canvas.width, canvas.height] = snapshot.frame_size;
    image.src = "data:image/jpeg;base64," + snapshot.jpeg;
    await image.decode();
    marking = markingFrame;
    frame.dataset.marking = String(marking);
    frame.hidden = false;
    draw(target);
  }

  function sameCamera(snapshot) {
    return snapshot.camera_uid === draft.camera_uid &&
      snapshot.frame_size.every((size, index) => size === draft.frame_size[index]);
  }

  el("pickBackground").onclick = () => run(async () => {
    const snapshot = await request("/api/pick/background", "POST", {
      points: draft.points.length === 4 ? draft.points : null,
      camera_uid: draft.camera_uid || null,
      frame_size: draft.frame_size || null,
    });
    if (draft.camera_uid && !sameCamera(snapshot)) {
      draft.points = [];
    }
    draft.camera_uid = snapshot.camera_uid;
    draft.frame_size = snapshot.frame_size;
    draft.background = snapshot.jpeg;
    points = draft.points;
    dirty = true;
    await showFrame(snapshot);
    showResult();
    await refreshSummary();
    showNotice("Đã chụp nền. Đặt một vật vào khung rồi bấm Thử định vị.");
  });

  el("pickMark").onclick = () => run(async () => {
    if (!draft.background) throw new Error("Chụp nền trống trước.");
    const markFrame = await request("/api/pick/frame");
    if (!sameCamera(markFrame)) throw new Error("Camera đã đổi. Chụp lại nền trống trước.");
    points = [];
    cursor = markFrame.frame_size.map(size => Math.floor(size / 2));
    canvas.setAttribute("aria-label", "Ảnh chọn mốc. Phím mũi tên di chuyển 1 px, giữ Shift để đi 20 px. Enter chọn, Escape hủy.");
    await showFrame(markFrame, undefined, true);
    updateControls();
    canvas.focus();
    showNotice("");
  });

  function choosePoint() {
    if (!marking || busy) return;
    points.push([...cursor]);
    if (points.length < 4) {
      draw();
      updateControls();
      return;
    }
    marking = false;
    frame.dataset.marking = "false";
    draft.points = points;
    dirty = true;
    draw();
    updateControls();
    width.focus();
    showNotice("Đã chọn 4 góc. Nhập kích thước X/Y rồi lưu hiệu chuẩn.");
  }

  function cancelMark() {
    marking = false;
    frame.dataset.marking = "false";
    cursor = null;
    points = draft.points;
    draw();
    updateControls();
    el("pickMark").focus();
    showNotice("Đã hủy lượt chọn mốc. Các mốc trước đó vẫn được giữ.");
  }
  el("pickCancelMark").onclick = cancelMark;
  canvas.onclick = event => {
    if (!marking || busy) return;
    const rect = canvas.getBoundingClientRect();
    cursor = [
      Math.max(0, Math.min(canvas.width - 1, (event.clientX - rect.left) * canvas.width / rect.width)),
      Math.max(0, Math.min(canvas.height - 1, (event.clientY - rect.top) * canvas.height / rect.height)),
    ];
    choosePoint();
  };
  canvas.onkeydown = event => {
    if (!marking || busy) return;
    const directions = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
    if (event.key === "Escape") cancelMark();
    else if (event.key === "Enter" || event.key === " ") choosePoint();
    else if (Object.hasOwn(directions, event.key)) {
      const step = event.shiftKey ? 20 : 1;
      cursor = [canvas.width, canvas.height].map((size, axis) =>
        Math.max(0, Math.min(size - 1, cursor[axis] + directions[event.key][axis] * step)));
      canvas.setAttribute("aria-label", "Con trỏ tại (" + cursor.join(", ") + ") px. Enter để chọn, Escape để hủy.");
      draw();
    } else return;
    event.preventDefault();
  };

  width.oninput = depth.oninput = light.onchange = () => {
    dirty = true;
    updateControls();
  };

  el("pickSave").onclick = () => run(async () => {
    if (!draft.background || marking || draft.points.length !== 4 || !(+width.value > 0 && +depth.value > 0)) {
      throw new Error("Cần ảnh nền, đủ 4 góc và kích thước X/Y lớn hơn 0.");
    }
    const setup = { ...draft, width_mm: +width.value, depth_mm: +depth.value, light_top: light.checked };
    await request("/api/pick/setup", "POST", setup);
    draft = setup;
    dirty = false;
    await refreshSummary();
    showNotice("Đã lưu hiệu chuẩn. Bấm Thử định vị để kiểm tra tọa độ theo mm.");
  });

  el("pickPreview").onclick = () => run(async () => {
    const size = summary?.background_frame_size;
    const useCalibration = !dirty && !!draft.camera_uid && draft.camera_uid === camera?.uid &&
      (!size || draft.frame_size.every((dimension, axis) => dimension === size[axis]));
    const snapshot = await request("/api/pick/frame?locate=true&calibrated=" + useCalibration);
    points = useCalibration && sameCamera(snapshot) ? draft.points : [];
    const { target } = snapshot;
    await showFrame(snapshot, target);
    showResult(target);
    showNotice("");
  });

  window.updatePickHardware = serial => {
    hardware = serial;
    updateControls();
  };

  window.updatePickCamera = info => {
    const changed = camera?.uid !== info?.uid;
    camera = info;
    if (changed) {
      if (marking) cancelMark();
      frame.hidden = true;
      showResult();
      refreshSummary();
    }
    updateControls();
    window.updateSampleVision?.(camera, summary);
  };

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
  refreshSummary();
  setInterval(refreshSummary, 8000);
})();
