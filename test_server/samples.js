(() => {
  const el = id => document.getElementById(id);
  const routeNames = new Map([
    ["transit", "Điểm trung chuyển · kẹp mở"],
    ["closed", "Góc kẹp đóng"],
  ]);
  for (const [zone, name] of [["BAC", "Bắc"], ["TRUNG", "Trung"], ["NAM", "Nam"], ["ERROR", "Lỗi"]]) {
    routeNames.set(zone + "_above", "Khay " + name + " · điểm phía trên");
    routeNames.set(zone + "_down", "Khay " + name + " · điểm hạ xuống");
  }
  const select = el("sampleRoute");
  for (const [key, label] of routeNames) select.add(new Option(label, key));

  let data = { points: [], routes: {} };
  let draft = null;
  let loaded = false;
  let busy = false;
  let active = false;
  let stopped = false;
  let connected = false;

  async function request(route, method = "GET") {
    const response = await fetch("/api/pick/" + route, { method, cache: "no-store" });
    const result = await response.json();
    if (!response.ok) {
      const detail = Array.isArray(result.detail) ? result.detail[0]?.msg : result.detail;
      throw new Error(detail || "Máy chủ chưa phản hồi.");
    }
    return result;
  }

  function notice(message, error = false) {
    el("sampleNotice").textContent = message;
    el("sampleNotice").classList.toggle("error", error);
  }

  function update() {
    const canEdit = loaded && !busy && !active;
    const canRead = canEdit && stopped && connected;
    el("sampleCapture").disabled = !canRead;
    el("sampleAbove").disabled = el("sampleSave").disabled = !canRead || !draft;
    el("samplePreview").disabled = !canEdit || data.points.length < 3;
    el("sampleRun").disabled = !canRead || data.points.length < 3;
    el("sampleRouteSave").disabled = !canRead;
    el("sampleList").querySelectorAll("button").forEach(button => { button.disabled = !canEdit; });
  }

  async function run(task) {
    if (busy) return;
    busy = true;
    update();
    try {
      await task();
    } catch (error) {
      notice(error.message, true);
    } finally {
      busy = false;
      update();
    }
  }

  async function render(snapshot) {
    const image = el("sampleImage");
    const canvas = el("sampleCanvas");
    [canvas.width, canvas.height] = snapshot.frame_size;
    image.src = "data:image/jpeg;base64," + snapshot.jpeg;
    await image.decode();
    el("sampleFrame").hidden = false;
    const ctx = canvas.getContext("2d");
    ctx.strokeStyle = "#4ade80";
    ctx.lineWidth = Math.max(2, canvas.width / 250);
    const [left, top, right, bottom] = snapshot.target.bbox;
    ctx.strokeRect(left, top, right - left, bottom - top);
    const [x, y] = snapshot.target.center_px;
    const span = Math.max(6, canvas.width / 100);
    ctx.strokeStyle = "#facc15";
    ctx.beginPath();
    ctx.moveTo(x - span, y);
    ctx.lineTo(x + span, y);
    ctx.moveTo(x, y - span);
    ctx.lineTo(x, y + span);
    ctx.stroke();
  }

  async function refresh() {
    data = await request("samples");
    const list = el("sampleList");
    list.replaceChildren();
    for (const [index, point] of data.points.entries()) {
      const item = document.createElement("li");
      const picture = document.createElement("img");
      const url = "/api/pick/samples/" + point.id + "/image";
      picture.src = url;
      picture.alt = "Vật tại điểm mẫu " + (index + 1);
      picture.loading = "lazy";
      const photo = document.createElement("a");
      photo.href = url;
      photo.target = "_blank";
      photo.append(picture);
      const title = document.createElement("span");
      title.textContent = `Điểm ${index + 1} · (${point.center_px.map(Math.round).join(", ")}) px · ${point.above_pose ? "Có tư thế phía trên" : "Chưa dạy phía trên"}`;
      const gripPhoto = document.createElement("a");
      gripPhoto.href = url + "?at_grip=true";
      gripPhoto.target = "_blank";
      gripPhoto.textContent = "Ảnh lúc lưu";
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "sm";
      remove.textContent = "Xóa";
      remove.onclick = () => {
        if (!window.confirm("Xóa điểm mẫu này và hai ảnh đi kèm?")) return;
        run(async () => {
          await request("samples/" + point.id, "DELETE");
          await refresh();
          notice("Đã xóa điểm mẫu.");
        });
      };
      item.append(photo, title, gripPhoto, remove);
      list.append(item);
    }
    el("sampleCount").textContent = `${data.points.length} điểm đã lưu`;
    el("sampleRouteCount").textContent = `${Object.keys(data.routes).length}/${routeNames.size} tư thế`;
    for (const option of select.options) {
      option.textContent = (data.routes[option.value] ? "✓ " : "") + routeNames.get(option.value);
    }
    update();
  }

  el("sampleCapture").onclick = () => run(async () => {
    draft = await request("samples/capture", "POST");
    await render(draft);
    notice("Đã chụp ảnh vật. Có thể lưu tư thế phía trên, sau đó hạ kẹp và lưu điểm gắp.");
  });

  el("sampleAbove").onclick = () => run(async () => {
    await request("samples/" + draft.id + "/above", "POST");
    notice("Đã đọc tư thế phía trên. Hạ kẹp xuống đúng điểm gắp rồi bấm Lưu điểm gắp + ảnh.");
  });

  el("sampleSave").onclick = () => run(async () => {
    const point = await request("samples/" + draft.id + "/save", "POST");
    draft = null;
    await refresh();
    el("sampleRecords").open = true;
    const [u, v] = point.center_px.map(Math.round);
    notice(`Đã lưu điểm (${u}, ${v}) px, góc servo và hai ảnh.`);
  });

  el("samplePreview").onclick = () => run(async () => {
    if (draft) throw new Error("Lưu điểm mẫu đang dạy trước khi xem nội suy.");
    const result = await request("samples/preview");
    await render(result);
    const [u, v] = result.target.center_px.map(Math.round);
    notice(`Tâm vật (${u}, ${v}) px · Góc gắp dự đoán ${result.predicted.pose.join("°, ")}°`);
  });

  el("sampleRun").onclick = () => run(async () => {
    if (draft) throw new Error("Lưu điểm mẫu đang dạy trước khi chạy.");
    const status = await request("start?samples=true", "POST");
    active = status.active;
    window.updatePickStatus?.(status);
    notice(status.message);
  });

  el("sampleRouteSave").onclick = () => run(async () => {
    const name = select.value;
    await request("samples/route/" + name, "POST");
    await refresh();
    notice("Đã lưu " + routeNames.get(name).toLowerCase() + ".");
  });

  window.updateSampleHardware = (serial, pick) => {
    stopped = serial?.belt_state === "STOPPED";
    connected = !!serial?.connected;
    active = !!pick?.active;
    update();
  };

  run(async () => {
    await refresh();
    loaded = true;
  });
})();
