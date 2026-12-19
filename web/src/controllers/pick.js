import { setText, setZoneBadge } from "./display.js";
export function setupPick(bridge) {
  const el = id => document.getElementById(id);
  const frame = el("pickFrame");
  const image = el("pickImage");
  const canvas = el("pickCanvas");
  const width = el("pickWidth");
  const depth = el("pickDepth");
  const light = el("pickLight");
  const notice = el("pickNotice");
  const slotSelect = el("pickCamSlot");
  const detectorSelect = el("pickDetector");
  const multiToggle = el("pickAllowMultiple");

  const errors = {
    size_changed: "Độ phân giải đã đổi. Chụp lại ảnh nền và chọn lại các góc.",
    empty: "Không thấy vật trong vùng gắp.",
    multiple: "Thấy nhiều vật trong vùng gắp.",
    edge: "Vật chạm mép vùng gắp.",
    no_top: "Không xác định được một mặt nắp sáng.",
    no_background: "Chụp ảnh băng chuyền trống để bật tách nền (hoặc chọn bộ định vị YOLO-OBB).",
    model_unavailable: "Chưa có trọng số YOLO-OBB định vị vật (ai_training/weights/parcel_locator_obb.pt).",
    scene_changed: "Ảnh đã thay đổi nhiều. Chụp lại nền trống nếu camera hoặc ánh sáng đã đổi.",
    partial: "Vật đang ở mép ảnh · chờ thấy trọn vật.",
  };

  let slot = 0;
  let camerasBySlot = {};
  let draft = { points: [] };
  let points = [];
  let marking = false;
  let loaded = false;
  let dirty = false;
  let busy = false;
  let liveRunning = false;
  let liveTimer = null;
  let liveLastTime = null;
  let camera = null;
  let hardware = {};
  let summary = null;
  let summaryPending = false;
  let parcelObbReady = false;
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

  function activeSlotName() {
    return "Camera " + (slot + 1);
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
    const canLocate = online && !busy && !marking && (
      background || (calibrated && !dirty) || parcelObbReady || detectorSelect?.value === "yolo"
    );
    el("pickBackground").disabled = !online || busy || marking || waitingBelt;
    if (el("pickAutoBelt")) el("pickAutoBelt").disabled = !online || busy || marking || waitingBelt;
    el("pickMark").disabled = !online || busy || marking || !draftMatches || !draft.background;
    el("pickSave").disabled = !online || busy || marking || !draftMatches || draft.points.length !== 4 || !hasSize;
    el("pickPreview").disabled = !canLocate;
    if (el("pickLiveToggle")) {
      el("pickLiveToggle").disabled = !canLocate && !liveRunning;
      el("pickLiveToggle").textContent = liveRunning ? "Dừng theo dõi liên tục" : "Theo dõi liên tục";
      el("pickLiveToggle").setAttribute("aria-pressed", String(liveRunning));
    }
    el("pickCancelMark").hidden = !marking;
    canvas.tabIndex = marking ? 0 : -1;
    setText("readyPick", calibrated ? "Đã lưu 4 mốc mm" : sameDevice && wrongSize ? "Cần chọn lại mốc · ảnh đổi cỡ"
      : background ? "Đã có nền · " + activeSlotName() : summary ? "Chưa hiệu chuẩn" : "Chờ cấu hình",
      calibrated || background ? "ok" : "warn");
    setText("pickGate", !loaded ? "Đang tải cấu hình định vị."
      : !online ? "Bật " + activeSlotName() + " ở Bước 1 và chờ có hình."
      : busy ? "Đang xử lý ảnh."
      : marking ? "Chọn đủ bốn mốc trên ảnh hoặc hủy lượt chọn."
      : waitingBelt ? "Dừng băng chuyền để chụp nền trống."
      : background || (calibrated && !dirty) ? activeSlotName() + " sẵn sàng định vị" + (parcelObbReady ? " · YOLO-OBB đã sẵn sàng." : ".")
      : parcelObbReady ? "Chưa có nền cho " + activeSlotName() + " · có thể dùng YOLO-OBB ngay hoặc chụp nền trống."
      : "Chụp nền trống cho " + activeSlotName() + " để bật thử định vị.");
    setText("pickMarkStatus", marking ? "Đang chọn mốc " + (points.length + 1) + "/4 · " +
      markNames[points.length] + ". Bấm trên ảnh hoặc dùng phím mũi tên và Enter."
      : !online ? "Cần " + activeSlotName() + " online." : !draftMatches || !draft.background ? "Chụp nền của " + activeSlotName() + " trước khi chọn mốc."
      : "Chọn các góc theo thứ tự trên sơ đồ.");
    setText("pickSaveStatus", !online ? "Cần " + activeSlotName() + " online."
      : marking || !draftMatches || draft.points.length !== 4 ? "Chọn đủ 4 mốc."
      : !hasSize ? "Nhập chiều rộng và chiều sâu lớn hơn 0."
      : dirty ? "Có thay đổi chờ lưu." : "");
  }

  function showResult(target) {
    const located = target?.status === "located";
    const objects = target?.objects || [];
    const coordinates = (point, decimals, unit) => point ? "(" + point.map(value => value.toFixed(decimals)).join(", ") + ") " + unit : "—";
    const statusText = !target ? "Chưa thử định vị"
      : located ? (objects.length > 1 ? `Đã định vị ${objects.length} vật · chọn vật #${(target.selected_index ?? 0) + 1}` : "Đã tìm thấy một vật")
      : errors[target.status] || "Chưa xác định được vật.";
    setText("pickResultStatus", statusText, located ? "ok" : target ? "warn" : "");
    setText("pickResultDetector", target?.detector === "yolo_obb" ? "YOLO11n-OBB" : target?.detector === "background" ? "Tách nền chống bóng" : "—");
    setText("pickResultPixels", coordinates(target?.center_px, 1, "px"));
    setText("pickResultTop", coordinates(target?.top_center_px, 1, "px"));
    setText("pickResultAngle", target?.angle_deg != null ? target.angle_deg.toFixed(1) + "°" : "—");
    setText("pickResultMm", coordinates(target?.xy_mm, 1, "mm"));
    const zone = el("pickResultZone");
    if (target?.zone) setZoneBadge(zone, target.zone);
    else {
      zone.className = "";
      zone.textContent = "—";
    }
    const list = el("pickObjectList");
    if (list) {
      list.replaceChildren(...objects.map((obj, idx) => {
        const item = document.createElement("li");
        const selected = target?.selected_index === idx;
        const head = document.createElement("div");
        head.className = "card-head";
        const title = document.createElement("strong");
        title.textContent = `Vật #${idx + 1}${selected ? " (Đang chọn)" : ""} · tâm ${coordinates(obj.center_px, 0, "px")}`;
        const badge = document.createElement("span");
        if (obj.zone) setZoneBadge(badge, obj.zone);
        else {
          badge.className = "badge " + (obj.partial ? "warn" : "ok");
          badge.textContent = obj.partial ? "Chạm mép" : (obj.parcel_class || "Hợp lệ");
        }
        head.append(title, badge);
        const meta = document.createElement("small");
        const parts = [];
        if (obj.top_center_px) parts.push("Nắp: " + coordinates(obj.top_center_px, 0, "px"));
        if (obj.angle_deg != null) parts.push("OBB: " + obj.angle_deg.toFixed(1) + "°");
        if (obj.xy_mm) parts.push("mm: " + coordinates(obj.xy_mm, 1, "mm"));
        if (obj.tracking_code) parts.push("Mã: " + obj.tracking_code);
        if (obj.confidence != null) parts.push("Conf: " + (obj.confidence * 100).toFixed(0) + "%");
        meta.textContent = parts.join(" · ");
        item.append(head, meta);
        return item;
      }));
    }
  }

  async function loadSavedSetup() {
    try {
      const saved = await request("/api/pick/setup?slot=" + slot);
      if (saved) {
        draft = saved;
        width.value = draft.width_mm;
        depth.value = draft.depth_mm;
        light.checked = draft.light_top;
        dirty = false;
      } else {
        draft = { points: [] };
        dirty = false;
      }
    } catch {
      draft = { points: [] };
    } finally {
      loaded = true;
    }
  }

  async function refreshSummary() {
    if (summaryPending) return;
    summaryPending = true;
    try {
      summary = await request("/api/pick/setup?summary=true&slot=" + slot);
      parcelObbReady = !!summary?.parcel_obb_ready;
    } catch {
      summary = null;
    } finally {
      summaryPending = false;
      updateControls();
      bridge.updateSampleVision?.(camera, summary, slot);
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
    function line(vertices, color, close, widthPx = 2.5) {
      if (!vertices?.length) return;
      ctx.beginPath();
      ctx.moveTo(...vertices[0]);
      vertices.slice(1).forEach(point => ctx.lineTo(...point));
      if (close) ctx.closePath();
      ctx.strokeStyle = color;
      ctx.lineWidth = widthPx * scale;
      ctx.stroke();
    }

    const quadPts = points.length ? points : (summary?.background_points || []);
    line(quadPts, "#38bdf8", quadPts.length === 4, 2);
    ctx.font = "bold " + Math.round(14 * scale) + "px system-ui";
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

    const objects = target?.objects || (target?.bbox ? [target] : []);
    objects.forEach((obj, idx) => {
      const isSelected = target?.status === "located" && (target.selected_index == null || target.selected_index === idx);
      const isEdge = obj.partial || ["partial", "edge"].includes(obj.status);
      if (obj.bbox) {
        const [left, top, right, bottom] = obj.bbox;
        if (isEdge) ctx.setLineDash([7 * scale, 5 * scale]);
        line([[left, top], [right, top], [right, bottom], [left, bottom]],
          isEdge ? "#facc15" : (isSelected ? "#4ade80" : "#94a3b8"), true, isSelected ? 2.5 : 1.8);
        ctx.setLineDash([]);
        const tag = "#" + (idx + 1) + (obj.zone ? " " + obj.zone : "") + (obj.angle_deg != null ? " " + obj.angle_deg.toFixed(0) + "°" : "");
        ctx.fillStyle = "rgba(8, 15, 27, 0.78)";
        ctx.fillRect(left, Math.max(0, top - 20 * scale), Math.max(54, tag.length * 8.2) * scale, 19 * scale);
        ctx.fillStyle = isSelected ? "#5ee9ad" : "#e2e8f0";
        ctx.fillText(tag, left + 4 * scale, Math.max(14 * scale, top - 5 * scale));
      }
      if (obj.obb?.length === 4) {
        line(obj.obb, "#7ddbf4", true, 1.5);
      }
      if (obj.center_px) {
        const [x, y] = obj.center_px;
        const tick = 9 * scale;
        line([[x - tick, y], [x + tick, y]], "#facc15", false, 2.2);
        line([[x, y - tick], [x, y + tick]], "#facc15", false, 2.2);
      }
      if (obj.top_center_px) {
        const [tx, ty] = obj.top_center_px;
        ctx.fillStyle = "#f472b6";
        ctx.beginPath();
        ctx.arc(tx, ty, 5 * scale, 0, Math.PI * 2);
        ctx.fill();
      }
    });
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

  async function captureBackground(autoBelt = false) {
    const snapshot = await request("/api/pick/background", "POST", {
      slot,
      auto_belt: autoBelt,
      points: !autoBelt && draft.points.length === 4 ? draft.points : null,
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
    await refreshSummary();
    await showFrame(snapshot);
    showResult();
    showNotice(autoBelt
      ? `Đã chụp nền và tự nhận vùng băng chuyền cho ${activeSlotName()}.`
      : `Đã chụp nền cho ${activeSlotName()}. Đặt vật vào khung rồi bấm Thử định vị.`);
  }

  el("pickBackground").onclick = () => run(() => captureBackground(false));
  if (el("pickAutoBelt")) el("pickAutoBelt").onclick = () => run(() => captureBackground(true));

  el("pickMark").onclick = () => run(async () => {
    if (!draft.background) throw new Error("Chụp nền trống trước.");
    const markFrame = await request("/api/pick/frame?slot=" + slot);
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
    await request("/api/pick/setup?slot=" + slot, "POST", setup);
    draft = setup;
    dirty = false;
    await refreshSummary();
    showNotice("Đã lưu hiệu chuẩn cho " + activeSlotName() + ". Bấm Thử định vị để kiểm tra tọa độ theo mm.");
  });

  async function fetchAndShowLocate() {
    const size = summary?.background_frame_size;
    const useCalibration = !dirty && !!draft.camera_uid && draft.camera_uid === camera?.uid &&
      (!size || draft.frame_size.every((dimension, axis) => dimension === size[axis]));
    const detector = detectorSelect?.value || "auto";
    const allowMultiple = multiToggle ? multiToggle.checked : true;
    const url = `/api/pick/frame?slot=${slot}&locate=true&calibrated=${useCalibration}&detector=${encodeURIComponent(detector)}&allow_multiple=${allowMultiple}`;
    const snapshot = await request(url);
    points = useCalibration && sameCamera(snapshot) ? draft.points : [];
    const { target } = snapshot;
    await showFrame(snapshot, target);
    showResult(target);
    showNotice("");
  }

  el("pickPreview").onclick = () => run(fetchAndShowLocate);

  function stopLive() {
    liveRunning = false;
    if (liveTimer) {
      clearTimeout(liveTimer);
      liveTimer = null;
    }
    updateControls();
  }

  async function liveStep() {
    if (!liveRunning) return;
    try {
      if (!document.hidden && !el("visionTest").hidden && !busy && !marking && camera?.active) {
        await fetchAndShowLocate();
      }
    } catch (err) {
      showNotice(err.message, true);
    } finally {
      if (liveRunning) liveTimer = setTimeout(liveStep, 450);
    }
  }

  if (el("pickLiveToggle")) {
    el("pickLiveToggle").onclick = () => {
      if (liveRunning) {
        stopLive();
      } else {
        liveRunning = true;
        updateControls();
        liveStep();
      }
    };
  }

  if (slotSelect) {
    slotSelect.onchange = () => {
      stopLive();
      slot = Number(slotSelect.value) || 0;
      camera = camerasBySlot[String(slot)] || null;
      if (marking) cancelMark();
      frame.hidden = true;
      showResult();
      loadSavedSetup().then(refreshSummary);
    };
  }
  if (detectorSelect) detectorSelect.onchange = updateControls;

  bridge.getPickSlot = () => slot;
  bridge.updatePickHardware = serial => {
    hardware = serial;
    updateControls();
  };

  bridge.updatePickCameras = (cams, obbReady) => {
    camerasBySlot = cams || {};
    if (obbReady !== undefined) parcelObbReady = !!obbReady;
    const info = camerasBySlot[String(slot)] || null;
    const changed = camera?.uid !== info?.uid;
    camera = info;
    if (changed) {
      stopLive();
      if (marking) cancelMark();
      frame.hidden = true;
      showResult();
      loadSavedSetup().then(refreshSummary);
    } else {
      updateControls();
      bridge.updateSampleVision?.(camera, summary, slot);
    }
  };

  bridge.updatePickCamera = info => {
    if (slot === 0 && !camerasBySlot["0"]) {
      bridge.updatePickCameras({ "0": info }, parcelObbReady);
    }
  };

  run(loadSavedSetup).then(refreshSummary);
  setInterval(refreshSummary, 8000);
}
