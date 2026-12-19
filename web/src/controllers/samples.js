import { setText } from "./display.js";
export function setupSamples(bridge) {
  const el = id => document.getElementById(id);
  const canvas = el("sampleCanvas");
  const image = el("sampleImage");
  const frame = el("sampleFrame");
  let points = [];
  let routes = {};
  let draft = null;
  let displayed = null;
  let completed = false;
  let loaded = false;
  let busy = false;
  let refreshing = false;
  let refreshVersion = 0;
  let hardware = {};
  let camera = null;
  let summary = null;
  let slot = 0;
  let autoState = { active: false, state: "idle", message: "" };
  let testState = { running: false, state: "idle", message: "Sẵn sàng thử gắp thả." };

  const ROUTE_DEFS = [
    ["transit", "Trung chuyển (kẹp MỞ)"],
    ["closed", "Góc đóng kẹp (lấy S5)"],
    ["BAC_above", "Khay BAC · Phía trên"],
    ["BAC_down", "Khay BAC · Điểm thả"],
    ["TRUNG_above", "Khay TRUNG · Phía trên"],
    ["TRUNG_down", "Khay TRUNG · Điểm thả"],
    ["NAM_above", "Khay NAM · Phía trên"],
    ["NAM_down", "Khay NAM · Điểm thả"],
    ["ERROR_above", "Khay ERROR · Phía trên"],
    ["ERROR_down", "Khay ERROR · Điểm thả"],
  ];

  async function request(route, method = "GET", body) {
    const response = await fetch("/api/pick/" + route, {
      method,
      cache: "no-store",
      ...(body !== undefined ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {}),
    });
    const result = await response.json();
    if (!response.ok) {
      const detail = Array.isArray(result.detail) ? result.detail[0]?.msg : result.detail;
      const error = new Error(detail || "Máy chủ chưa phản hồi.");
      error.status = response.status;
      throw error;
    }
    return result;
  }

  function notice(message, error = false) {
    setText("sampleNotice", message, error ? "err" : "");
  }

  function coordinates(point) {
    return "(" + point.map(Math.round).join(", ") + ") px";
  }

  function compatiblePoints(uid, frameSize) {
    if (!uid || !frameSize) return [];
    return points.flatMap((point, index) => point.camera_uid === uid &&
      point.frame_size.every((size, axis) => size === frameSize[axis]) ? [{ point, index }] : []);
  }

  function camLabel() {
    return "Camera " + (slot + 1);
  }

  function update() {
    const size = summary?.camera_uid === camera?.uid ? summary?.background_frame_size : null;
    const compatible = compatiblePoints(camera?.uid, size);
    const visionGate = !camera?.active ? `Bật ${camLabel()} và chờ có ảnh.`
      : !summary ? "Chờ dữ liệu cấu hình định vị."
      : !size ? `Chụp nền trống cho ${camLabel()} ở Bước 2.` : "";
    const motionGate = !hardware.connected ? "Kết nối ESP32 để dạy điểm."
      : !hardware.uart_live ? "Chờ ESP32 phản hồi qua UART."
      : hardware.belt_state !== "STOPPED" ? "Dừng băng chuyền ở Bước 3 và chờ xác nhận STOPPED." : "";
    const gate = !loaded ? "Đang tải điểm mẫu." : busy ? "Đang xử lý." : visionGate || motionGate;
    const step = draft ? (draft.above_pose ? 2 : 1) : 0;
    el("sampleCapture").disabled = !!gate || !!draft;
    el("sampleAbove").disabled = !!gate || !draft;
    el("sampleSave").disabled = !!gate || !draft?.above_pose;
    el("sampleCancel").disabled = busy || !draft;
    el("sampleList").querySelectorAll("button").forEach(button => { button.disabled = !loaded || busy; });
    const previewGate = !loaded ? "Đang tải điểm mẫu." : busy ? "Đang xử lý."
      : draft ? "Lưu hoặc hủy bản nháp trước khi xem trước."
      : visionGate || (compatible.length < 3 ? `Cần ít nhất 3 điểm cùng ${camLabel()} và kích thước ảnh.` : "");
    el("samplePreview").disabled = !!previewGate;
    setText("samplePreviewGate", previewGate);
    setText("sampleGate", gate || (step === 0 ? `Đặt vật dưới ${camLabel()} rồi bấm Chụp vật để bắt đầu.`
      : step === 1 ? "Đưa kẹp đến phía trên vật và lưu tư thế để mở khóa bước 3."
      : "Hạ kẹp tới điểm tiếp xúc rồi lưu. Có thể ghi lại tư thế phía trên nếu cần."), gate ? "warn" : "");
    setText("sampleDraftStatus", draft ? "Bản nháp " + coordinates(draft.target.center_px) + " · " +
      (draft.above_pose ? "Đã có tư thế phía trên" : "Chưa có tư thế phía trên") : completed ? "Đã lưu điểm mẫu." : "Chưa có bản nháp.");
    for (let index = 0; index < 3; index++) {
      const label = el("sampleStep" + (index + 1));
      const item = label.parentElement;
      const state = completed || index < step ? "done" : index === step && (!gate || draft || busy) ? "active" : "waiting";
      item.dataset.state = state;
      if (state === "active") item.setAttribute("aria-current", "step");
      else item.removeAttribute("aria-current");
      setText(label.id, { done: "Xong", active: "Đang thực hiện", waiting: "Chờ" }[state], state === "done" ? "ok" : "");
    }

    const count = points.length;
    setText("readySamples", !loaded ? "Đang tải" : count + " điểm · " + (!size ? (
      count < 3 ? "Chưa đủ ≥3 điểm" : "Chờ nền để đối chiếu") : compatible.length < 3
      ? compatible.length + " phù hợp, cần ≥3" : compatible.length + " phù hợp · đủ số lượng"),
      size && compatible.length >= 3 ? "ok" : "warn");

    // Route table & pick test buttons
    const canMove = !busy && !motionGate && !autoState.active && !testState.running;
    const routeBody = el("routeTableBody");
    if (routeBody) {
      routeBody.querySelectorAll("button[data-route-save]").forEach(btn => { btn.disabled = !canMove; });
      routeBody.querySelectorAll("button[data-route-go]").forEach(btn => {
        btn.disabled = !canMove || !routes[btn.dataset.routeGo];
      });
    }
    if (el("pickDryRun")) el("pickDryRun").disabled = busy || !camera?.active;
    if (el("pickRunOnce")) el("pickRunOnce").disabled = !canMove || !camera?.active;
    if (el("pickCameraTrial")) el("pickCameraTrial").disabled = !canMove || !camera?.active || !size;
    if (el("pickAutoStart")) el("pickAutoStart").disabled = !canMove || !camera?.active || !size;
    if (el("pickAutoStop")) el("pickAutoStop").disabled = !hardware.connected;
  }

  async function run(task) {
    if (busy) return;
    busy = true;
    notice("");
    update();
    try {
      await task();
    } catch (error) {
      notice(error.message, true);
      setText("pickTestStatus", error.message, "err");
    } finally {
      busy = false;
      update();
    }
  }

  function renderRoutes() {
    const body = el("routeTableBody");
    if (!body) return;
    let savedCount = 0;
    body.replaceChildren(...ROUTE_DEFS.map(([name, desc]) => {
      const pose = routes[name];
      if (pose) savedCount += 1;
      const tr = document.createElement("tr");
      const tdName = document.createElement("th");
      tdName.scope = "row";
      tdName.textContent = name;
      const tdDesc = document.createElement("td");
      tdDesc.textContent = desc;
      const tdPose = document.createElement("td");
      tdPose.textContent = pose ? pose.map(a => a + "°").join(", ") : "Chưa lưu";
      if (!pose) tdPose.className = "muted";
      const tdActions = document.createElement("td");
      const wrap = document.createElement("div");
      wrap.className = "row";
      const saveBtn = document.createElement("button");
      saveBtn.type = "button";
      saveBtn.textContent = "Lưu góc hiện tại";
      saveBtn.dataset.routeSave = name;
      saveBtn.onclick = () => run(async () => {
        const res = await request("samples/route/" + encodeURIComponent(name), "POST");
        routes[name] = res.pose;
        renderRoutes();
        notice(`Đã lưu tư thế ${name}: ${res.pose.join(", ")}°.`);
      });
      const goBtn = document.createElement("button");
      goBtn.type = "button";
      goBtn.textContent = "Đi tới";
      goBtn.dataset.routeGo = name;
      goBtn.onclick = () => run(async () => {
        setText("pickTestStatus", `Đang di chuyển mượt tới tư thế ${name}…`);
        const res = await request("move-pose", "POST", { route: name });
        setText("pickTestStatus", `Đã tới tư thế ${name}: ${res.pose.join(", ")}° (băng chuyền STOPPED).`, "ok");
      });
      wrap.append(saveBtn, goBtn);
      tdActions.append(wrap);
      tr.append(tdName, tdDesc, tdPose, tdActions);
      return tr;
    }));
    if (el("routeCount")) el("routeCount").textContent = `${savedCount}/${ROUTE_DEFS.length}`;
    update();
  }

  function renderPlan(plan) {
    const box = el("pickPlanBox");
    const tbody = el("pickPlanRows");
    if (!box || !tbody) return;
    if (!plan?.steps?.length) {
      box.hidden = true;
      return;
    }
    tbody.replaceChildren(...plan.steps.map(item => {
      const tr = document.createElement("tr");
      const cells = [String(item.index), item.label, ...item.pose.map(a => a + "°")];
      cells.forEach(text => {
        const td = document.createElement("td");
        td.textContent = text;
        tr.append(td);
      });
      return tr;
    }));
    box.hidden = false;
  }

  function buildTestPayload(dryRun) {
    return {
      slot,
      mode: el("pickTestMode")?.value || "samples",
      zone: el("pickTestZone")?.value || "AUTO",
      detector: el("pickTestDetector")?.value || "auto",
      dry_run: dryRun,
      use_top_center: !!el("pickTestTopCenter")?.checked,
      use_obb_rotate: !!el("pickTestObbRotate")?.checked,
    };
  }

  if (el("pickDryRun")) {
    el("pickDryRun").onclick = () => run(async () => {
      const plan = await request("test-cycle", "POST", buildTestPayload(true));
      renderPlan(plan);
      const center = plan.target?.center_px ? coordinates(plan.target.center_px) : "—";
      setText(
        "pickTestStatus",
        `[Dry-run OK] ${camLabel()} · tâm ${center} · khay ${plan.zone}${plan.tracking_code ? " (" + plan.tracking_code + ")" : ""} · ${plan.steps.length} bước sẵn sàng.`,
        "ok",
      );
    });
  }

  if (el("pickRunOnce")) {
    el("pickRunOnce").onclick = () => run(async () => {
      const preview = await request("test-cycle", "POST", buildTestPayload(true));
      renderPlan(preview);
      const ok = window.confirm(
        `Chạy thật chu trình gắp thả 10 bước vào khay ${preview.zone}?\n` +
        `Tâm vật: ${coordinates(preview.target.center_px)} · Băng chuyền sẽ giữ STOPPED.\n` +
        `Đảm bảo vùng cánh tay thông thoáng trước khi bấm OK.`
      );
      if (!ok) return;
      setText("pickTestStatus", `Đang chạy chu trình test gắp thả vào khay ${preview.zone}…`, "warn");
      const res = await request("test-cycle", "POST", buildTestPayload(false));
      renderPlan(res);
      setText("pickTestStatus", `Hoàn tất chu trình gắp thả vào khay ${res.zone}!`, "ok");
    });
  }

  if (el("pickCameraTrial")) {
    el("pickCameraTrial").onclick = () => run(async () => {
      const res = await request("auto/camera-trial", "POST", { slot, samples: true });
      setText("pickTestStatus", res.message || "Đã bật chạy thử dừng băng chuyền bằng camera.");
    });
  }

  if (el("pickAutoStart")) {
    el("pickAutoStart").onclick = () => run(async () => {
      const samplesMode = (el("pickTestMode")?.value || "samples") === "samples";
      const ok = window.confirm("Bật chế độ gắp thả tự động có chạy băng chuyền? Đảm bảo tay đang ở đúng tư thế transit.");
      if (!ok) return;
      const res = await request("auto/start", "POST", { slot, samples: samplesMode });
      setText("pickTestStatus", res.message || "Đã bật chế độ gắp thả tự động.", "ok");
    });
  }

  if (el("pickAutoStop")) {
    el("pickAutoStop").onclick = () => run(async () => {
      const res = await request("auto/stop", "POST");
      setText("pickTestStatus", res.message || "Đã gửi lệnh dừng.");
    });
  }

  function convexHull(vertices) {
    const sorted = [...vertices].sort(([ax, ay], [bx, by]) => ax - bx || ay - by);
    const unique = sorted.filter(([x, y], index) => !index || x !== sorted[index - 1][0] || y !== sorted[index - 1][1]);
    if (unique.length < 3) return unique;
    const cross = ([ax, ay], [bx, by], [cx, cy]) => (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
    function half(ordered) {
      const chain = [];
      for (const point of ordered) {
        while (chain.length >= 2 && cross(chain.at(-2), chain.at(-1), point) <= 0) chain.pop();
        chain.push(point);
      }
      return chain.slice(0, -1);
    }
    return [...half(unique), ...half(unique.reverse())];
  }

  function drawMap() {
    if (!displayed) return;
    const { snapshot, uid, explanation } = displayed;
    const compatible = compatiblePoints(uid, snapshot.frame_size);
    const hull = convexHull(compatible.map(({ point }) => point.center_px));
    const usedIds = new Set(snapshot.predicted?.samples || []);
    const used = compatible.filter(({ point }) => usedIds.has(point.id));
    const ctx = canvas.getContext("2d");
    const unit = Math.max(0.75, canvas.width / 640);
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.lineWidth = 2 * unit;

    function path(vertices, stroke, fill) {
      if (vertices.length < 2) return;
      ctx.beginPath();
      ctx.moveTo(...vertices[0]);
      for (const vertex of vertices.slice(1)) ctx.lineTo(...vertex);
      if (fill && vertices.length >= 3) {
        ctx.closePath();
        ctx.fillStyle = fill;
        ctx.fill();
      }
      ctx.strokeStyle = stroke;
      ctx.stroke();
    }

    path(hull, "#54c9ff", "#54c9ff1a");
    path(used.map(({ point }) => point.center_px), "#8becef", "#42d9ce66");
    const target = snapshot.target;
    if (target?.bbox) {
      const [left, top, right, bottom] = target.bbox;
      ctx.strokeStyle = target.status === "located" ? "#5ee9ad" : "#ffd270";
      if (target.status !== "located") ctx.setLineDash([6 * unit, 4 * unit]);
      ctx.strokeRect(left, top, right - left, bottom - top);
      ctx.setLineDash([]);
    }
    if (target?.center_px) {
      const [x, y] = target.center_px;
      const tick = 9 * unit;
      ctx.setLineDash([6 * unit, 4 * unit]);
      for (const { point } of used) path([point.center_px, [x, y]], "#ffd270");
      ctx.setLineDash([]);
      path([[x - tick, y], [x + tick, y]], "#ffd270");
      path([[x, y - tick], [x, y + tick]], "#ffd270");
    }
    ctx.font = "bold " + 12 * unit + "px system-ui";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    for (const { point, index } of compatible) {
      const active = usedIds.has(point.id);
      const radius = (active ? 11 : 9) * unit;
      const [x, y] = point.center_px.map((value, axis) => Math.max(radius, Math.min(snapshot.frame_size[axis] - radius, value)));
      ctx.beginPath();
      ctx.arc(x, y, radius, 0, Math.PI * 2);
      ctx.fillStyle = "#101b2b";
      ctx.fill();
      ctx.lineWidth = (active ? 4 : 2) * unit;
      ctx.strokeStyle = point.above_pose ? "#5ee9ad" : "#ffd270";
      ctx.stroke();
      ctx.fillStyle = "#f0f5ff";
      ctx.fillText(String(index + 1), x, y);
    }

    const usedPoints = used.length ? " Điểm dùng để nội suy · " + used.map(({ index }) => index + 1).join(", ") + "." : "";
    const center = target?.center_px ? " Tâm vật " + coordinates(target.center_px) + "." : "";
    setText("sampleMapStatus", compatible.length + " điểm cùng camera và kích thước ảnh." + center + usedPoints +
      (explanation ? " " + explanation : ""));
  }

  function renderPrediction(predicted) {
    el("samplePrediction").hidden = !predicted;
    if (!predicted) return;
    const rows = [["Phía trên vật", predicted.above_pose], ["Điểm tiếp xúc gắp", predicted.pose]];
    el("sampleAngles").replaceChildren(...rows.map(([name, pose]) => {
      const row = document.createElement("tr");
      const heading = document.createElement("th");
      heading.scope = "row";
      heading.textContent = name;
      row.append(heading);
      for (let index = 0; index < 6; index++) {
        const cell = document.createElement("td");
        cell.textContent = pose ? pose[index] + "°" : "—";
        row.append(cell);
      }
      return row;
    }));
  }

  async function render(snapshot, uid, explanation = "") {
    image.src = "data:image/jpeg;base64," + snapshot.jpeg;
    await image.decode();
    if (camera?.uid !== uid) return;
    [canvas.width, canvas.height] = snapshot.frame_size;
    displayed = { snapshot, uid, explanation };
    frame.hidden = false;
    drawMap();
    renderPrediction(snapshot.predicted);
  }

  function clearMap() {
    displayed = null;
    frame.hidden = true;
    renderPrediction(null);
  }

  function photoLink(url, label) {
    const link = document.createElement("a");
    link.href = url;
    link.target = "_blank";
    link.rel = "noopener";
    link.textContent = label;
    return link;
  }

  function renderList() {
    const list = el("sampleList");
    list.replaceChildren(...points.map((point, index) => {
      const item = document.createElement("li");
      const url = "/api/pick/samples/" + encodeURIComponent(point.id) + "/image";
      const picture = document.createElement("img");
      picture.src = url;
      picture.alt = "Ảnh sạch của điểm " + (index + 1);
      picture.loading = "lazy";
      const photo = photoLink(url, "");
      photo.append(picture);
      const details = document.createElement("div");
      const title = document.createElement("strong");
      title.textContent = "Điểm " + (index + 1) + " · " + coordinates(point.center_px) + " · cam " + point.camera_uid.slice(-6);
      const badge = document.createElement("span");
      badge.className = "badge " + (point.above_pose ? "ok" : "warn");
      badge.textContent = point.above_pose ? "Có tư thế phía trên" : "Thiếu tư thế phía trên";
      const poses = document.createElement("p");
      poses.className = "muted";
      const format = pose => pose.map(angle => angle + "°").join(", ");
      poses.textContent = "S0–S5 · Gắp " + format(point.pose) +
        (point.above_pose ? " · Phía trên " + format(point.above_pose) : "");
      const links = document.createElement("div");
      links.className = "row";
      links.append(photoLink(url, "Ảnh sạch"), photoLink(url + "?at_grip=true", "Ảnh lúc gắp"));
      details.append(title, document.createTextNode(" "), badge, poses, links);
      const remove = document.createElement("button");
      remove.type = "button";
      remove.textContent = "Xóa";
      remove.setAttribute("aria-label", "Xóa điểm mẫu " + (index + 1));
      remove.onclick = () => {
        if (!window.confirm("Xóa điểm mẫu này và hai ảnh đi kèm?")) return;
        run(async () => {
          await request("samples/" + encodeURIComponent(point.id), "DELETE");
          const snapshot = displayed?.snapshot;
          if (snapshot?.predicted) {
            delete snapshot.predicted;
            renderPrediction(null);
          }
          points = points.filter(entry => entry.id !== point.id);
          renderList();
          drawMap();
          await refresh();
          notice("Đã xóa điểm mẫu.");
        });
      };
      item.append(photo, details, remove);
      return item;
    }));
    setText("sampleCount", points.length + " điểm đã lưu");
  }

  async function refresh() {
    const version = ++refreshVersion;
    refreshing = true;
    try {
      const result = await request("samples");
      if (version !== refreshVersion) return;
      if (!loaded || JSON.stringify(result.points) !== JSON.stringify(points)) {
        points = result.points;
        if (displayed?.snapshot.predicted) {
          delete displayed.snapshot.predicted;
          renderPrediction(null);
        }
        renderList();
        drawMap();
      }
      if (!loaded || JSON.stringify(result.routes) !== JSON.stringify(routes)) {
        routes = result.routes || {};
        renderRoutes();
      }
      loaded = true;
    } finally {
      if (version === refreshVersion) {
        refreshing = false;
        update();
      }
    }
  }

  el("sampleCapture").onclick = () => run(async () => {
    completed = false;
    const uid = camera.uid;
    const captured = await request("samples/capture?slot=" + slot, "POST");
    if (camera?.uid !== uid) throw new Error(camLabel() + " đã đổi. Chụp lại vật.");
    draft = captured;
    await render(captured, uid);
    notice("Đã chụp ảnh sạch. Đưa kẹp tới tư thế phía trên.");
  });

  el("sampleAbove").onclick = () => run(async () => {
    const current = draft;
    const result = await request("samples/" + encodeURIComponent(current.id) + "/above", "POST");
    if (draft !== current) return;
    draft.above_pose = result.above_pose;
    notice("Đã lưu tư thế phía trên. Hạ kẹp tới điểm tiếp xúc rồi lưu.");
  });

  el("sampleSave").onclick = () => run(async () => {
    const point = await request("samples/" + encodeURIComponent(draft.id) + "/save", "POST");
    draft = null;
    completed = true;
    await refresh();
    el("sampleRecords").open = true;
    notice("Đã lưu điểm " + coordinates(point.center_px) + ", hai tư thế và hai ảnh.");
  });

  el("sampleCancel").onclick = () => {
    draft = null;
    completed = false;
    clearMap();
    notice("Đã hủy bản nháp. Có thể đặt lại vật và chụp ảnh mới.");
    update();
    el("sampleCapture").focus();
  };

  el("samplePreview").onclick = () => run(async () => {
    const uid = camera.uid;
    clearMap();
    try {
      const result = await request("samples/preview?slot=" + slot + "&allow_multiple=true");
      await render(result, uid);
      notice(result.predicted.above_pose ? "Đã tính hai tư thế từ các điểm được tô sáng."
        : "Đã tính tư thế gắp. Một hoặc nhiều điểm được dùng thiếu tư thế phía trên.");
    } catch (error) {
      if (error.status === 409) {
        const snapshot = await request("frame?slot=" + slot + "&locate=true&calibrated=false&allow_multiple=true").catch(() => null);
        if (snapshot?.camera_uid === uid) await render(snapshot, uid, error.message);
      }
      throw error;
    }
  });

  bridge.updateSampleHardware = serial => {
    hardware = serial;
    update();
  };

  bridge.updateSampleVision = (info, metadata, nextSlot = 0) => {
    const changed = camera?.uid !== info?.uid || slot !== nextSlot;
    slot = nextSlot;
    if (changed) {
      if (draft) notice(camLabel() + " đã đổi. Chụp vật để bắt đầu bản nháp mới.", true);
      draft = null;
      completed = false;
      clearMap();
    }
    camera = info;
    summary = metadata;
    update();
  };

  bridge.updatePickTestStatus = (tState, aState) => {
    if (tState) testState = tState;
    if (aState) autoState = aState;
    const badge = el("pickTestBadge");
    if (badge) {
      if (testState.running) {
        setText("pickTestBadge", `Đang chạy ${testState.step}/${testState.total_steps}`, "warn");
      } else if (autoState.active) {
        setText("pickTestBadge", "Tự động · " + autoState.state, "ok");
      } else if (testState.state === "done") {
        setText("pickTestBadge", "Hoàn tất", "ok");
      } else if (testState.state === "fault" || autoState.state === "fault") {
        setText("pickTestBadge", "Lỗi / Đã dừng", "err");
      } else {
        setText("pickTestBadge", "Sẵn sàng", "");
      }
    }
    if (testState.running && testState.message) {
      setText("pickTestStatus", testState.message, "warn");
    } else if (autoState.active && autoState.message) {
      setText("pickTestStatus", "[Tự động] " + autoState.message, "ok");
    }
    update();
  };

  const syncSamples = () => {
    if (!busy && !refreshing) refresh().catch(error => { if (!loaded) notice(error.message, true); });
  };
  syncSamples();
  setInterval(syncSamples, 8000);
}
