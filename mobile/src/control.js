const $ = id => document.getElementById(id);

export function setupControl(client, openConsole) {
  let state, busy = false, epoch = 0, statusTimer, frameTimer, photoId, ready = false;
  const slot = () => Number($("lens").value);
  const query = () => {
    const box = !$("pickOptions").hidden && slot() === 0 && $("pickMode").value === "box";
    return "slot=" + slot() + (box ? "&mode=box&lift_qr=fallback" : "&mode=pick");
  };
  const active = id => id === epoch && !$("operations").hidden && !document.hidden;
  const manual = { homeArm: "arm/home", openGrip: "line/grip/open", closeGrip: "line/grip/close", stopBelt: "belt/stop" };
  const review = () => state?.pick_state === "awaiting_review" && state.pending_review;

  function buttons() {
    const blocked = busy || !state?.online || state.testing;
    $("lens").disabled = busy || !!state?.mode;
    $("pickMode").disabled = busy || !!state?.mode || slot() !== 0;
    $("observe").disabled = busy || !state?.cameras[slot()]?.active || !!state.mode;
    $("auto").disabled = busy || !state || (!state.mode && (blocked || ready !== query() || state.belt !== "STOPPED"));
    $("auto").textContent = state?.mode ? "Dừng tự động" : "Chạy tự động";
    for (const id of Object.keys(manual)) {
      $(id).disabled = blocked || !!state.mode || (id !== "stopBelt" && state.belt !== "STOPPED");
    }
    $("good").disabled = $("tune").disabled = blocked || !review();
  }

  function hideFrame(message) {
    $("frame").hidden = true;
    $("frame").removeAttribute("src");
    $("feed").textContent = message;
  }

  async function frame(id) {
    if (!active(id)) return;
    const index = slot();
    if (state?.cameras[index]?.active) {
      try {
        const expiry = setTimeout(() => {
          if (active(id) && index === slot()) hideFrame("Chờ ảnh mới từ trạm…");
        }, 1800);
        const src = await client.image("/api/line/frame/" + index).finally(() => clearTimeout(expiry));
        if (!active(id)) return;
        if (index === slot() && state?.cameras[index]?.active) {
          $("frame").src = src;
          $("frame").hidden = false;
          $("feed").textContent = "Ảnh lúc " + new Date().toLocaleTimeString("vi-VN");
        }
      } catch { if (active(id)) hideFrame("Gián đoạn hình ảnh. Đang thử lại…"); }
    } else hideFrame("Chờ camera tại trạm.");
    if (active(id)) frameTimer = setTimeout(() => frame(id), 280);
  }

  async function poll(id) {
    if (!active(id)) return;
    try {
      const next = await client.request("/api/line/status");
      if (!active(id)) return;
      state = next;
      if (next.mode) {
        $("lens").value = String(next.slot);
        $("pickMode").value = next.mode;
      }
      const index = slot();
      if (next.mode || !next.online || !next.cameras[index]?.active) ready = false;
      buttons();
      let message = next.fault || next.message || "Đã kết nối";
      if (next.mode === "box") {
        const lift = { fallback: "Nâng đọc lại", off: "Lỗi vào ERR", verify: "Đối chiếu sau khi nâng" };
        message = "Hộp IR · " + (lift[next.lift_qr] || "Auto") + " · " + message;
      }
      if (!next.online) message = "Mất kết nối ESP32";
      else if (!next.mode && next.cameras[index]?.active) {
        const params = query();
        const result = await client.request("/api/line/readiness?" + params);
        if (!active(id)) return;
        if (params === query()) {
          ready = result.ready ? params : false;
          message = ready ? result.description || "Sẵn sàng" : result.message || "Chưa sẵn sàng";
        }
      }
      $("machine").textContent = message + " · " + ({ STOPPED: "Băng đã dừng", RUNNING: "Băng đang chạy" }[next.belt] || "Chưa rõ trạng thái băng");
      const item = review();
      $("review").hidden = !item;
      if (item && photoId !== item.attempt_id) {
        photoId = item.attempt_id;
        $("attemptPhoto").hidden = true;
        $("attemptInfo").textContent = "Khu vực " + item.zone;
        try {
          const src = await client.image("/api/train-tay/history/" + encodeURIComponent(photoId) + "/image?kind=confirm");
          if (!active(id)) return;
          $("attemptPhoto").src = src;
          $("attemptPhoto").hidden = false;
        } catch { if (active(id)) $("attemptInfo").textContent += " · Không tải được ảnh."; }
      }
    } catch {
      if (!active(id)) return;
      state = null;
      $("machine").textContent = "Mất kết nối. Đang kiểm tra lại…";
      $("review").hidden = true;
      hideFrame("");
    }
    if (!active(id)) return;
    buttons();
    statusTimer = setTimeout(() => poll(id), 850);
  }

  function close() {
    epoch++;
    clearTimeout(statusTimer);
    clearTimeout(frameTimer);
    document.body.classList.remove("operating");
    $("operations").hidden = true;
    $("review").hidden = true;
    $("attemptPhoto").removeAttribute("src");
    hideFrame("");
    state = photoId = null;
    busy = ready = false;
  }

  async function send(path, label, body) {
    if (busy || !state || (label && !confirm(label + "? Chỉ xác nhận khi vùng làm việc an toàn."))) return;
    const id = epoch;
    busy = true;
    buttons();
    $("commandResult").textContent = "Đang gửi lệnh…";
    try {
      await client.request("/api/" + path, { method: "POST", body });
      if (active(id)) $("commandResult").textContent = "Máy trạm đã nhận lệnh.";
    } catch (error) {
      if (active(id)) $("commandResult").textContent = error.status ? error.message : "Chưa xác nhận được lệnh. Kiểm tra tại trạm.";
    } finally {
      if (active(id)) { busy = false; state = null; buttons(); }
    }
  }

  $("operate").onclick = () => {
    close();
    document.body.classList.add("operating");
    $("operations").hidden = false;
    $("commandResult").textContent = $("stopResult").textContent = "";
    $("machine").textContent = "Đang đọc trạng thái…";
    buttons();
    window.scrollTo(0, 0);
    poll(epoch);
    frame(epoch);
  };
  $("exitControl").onclick = close;
  $("lens").onchange = () => {
    if (slot() !== 0) $("pickMode").value = "pick";
    ready = false;
    hideFrame("Đang chuyển camera…");
    buttons();
  };
  $("pickMode").onchange = () => { ready = false; buttons(); };
  $("consoleLink").onclick = openConsole;
  $("observe").onclick = () => send("line/observe?slot=" + slot());
  $("auto").onclick = () => state?.mode ? send("line/stop") : send("line/start?" + query(), "Chạy tự động");
  for (const [id, path] of Object.entries(manual)) {
    $(id).onclick = () => send(path, id === "stopBelt" ? "" : $(id).textContent);
  }
  for (const [id, rating] of [["good", "good"], ["tune", "needs_tune"]]) {
    $(id).onclick = () => {
      const item = review();
      if (item) send("line/review-continue", $(id).textContent, { attempt_id: item.attempt_id, rating });
    };
  }
  $("stopNow").onclick = async () => {
    const id = epoch;
    $("stopResult").textContent = "Đang yêu cầu dừng…";
    try {
      await client.request("/api/system/estop", { method: "POST" });
      if (active(id)) $("stopResult").textContent = "Đã gửi lệnh dừng khẩn cấp.";
    } catch {
      if (active(id)) $("stopResult").textContent = "Chưa xác nhận được lệnh dừng. Kiểm tra thiết bị ngay.";
    }
  };
  return close;
}
