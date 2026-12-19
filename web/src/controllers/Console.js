import { setText, setZoneBadge } from "./display.js";
import { setupPick } from "./pick.js";
import { setupArm } from "./arm.js";
import { setupSamples } from "./samples.js";

export function setupConsole(setOnline, setPortsAvailable) {
  const bridge = {};
  setupPick(bridge);
  setupArm(bridge);
  setupSamples(bridge);
  async function post(url, body = null) {
    const opts = { method: "POST", headers: { "Content-Type": "application/json" } };
    if (body) opts.body = JSON.stringify(body);
    const res = await fetch(url, opts);
    return res.json();
  }

  async function systemEstop() {
    try {
      const result = await post("/api/system/estop");
      if (!result.ok) window.alert(result.detail || "Không gửi được lệnh dừng đến ESP32.");
      else setText("hardwareNotice", "Đã gửi E-STOP. Kiểm tra trạng thái băng chuyền và cánh tay.");
    } catch {
      window.alert("Mất kết nối với máy chủ khi gửi lệnh dừng.");
    }
    syncCameras();
  }

  async function runHardware(url, body) {
    const notice = document.getElementById("hardwareNotice");
    try {
      const result = await post(url, body);
      notice.textContent = result.ok ? "" : result.detail || result.message || "Không gửi được lệnh đến ESP32.";
      if (result.status) updateStatus(result.status);
      else syncCameras();
    } catch {
      notice.textContent = "Máy chủ thử nghiệm chưa phản hồi.";
    }
  }

  function sendCmd(command) { runHardware("/api/serial/command", { command }); }
  function setBeltSpeed() {
    runHardware("/api/belt/speed", { speed_pct: Number(document.getElementById("speedSlider").value) });
  }

  function sendCustomCmd() {
    const inp = document.getElementById("cmdInput");
    if (!inp.value.trim()) return;
    sendCmd(inp.value.trim());
    inp.value = "";
  }

  function connectPort() {
    const port = document.getElementById("portSelect").value;
    runHardware("/api/serial/connect", { port });
  }

  const scans = [{}, {}];
  const SCAN_INTERVAL = 125;
  const SCAN_IDLE_INTERVAL = 750;
  const SCAN_MISS_GRACE = 250;

  function setScanStatus(slot, message, success = false) {
    const element = document.getElementById(`cam${slot}ScanStatus`);
    if (element.textContent !== message) element.textContent = message;
    element.classList.toggle("success", success);
    if (!success && scans[slot].overlay) {
      scans[slot].overlay = null;
      drawScanOverlay(slot);
    }
  }

  function addScanCorners(path, points) {
    const [a, b, c, d] = points;
    const dx = ((b[0] + c[0]) - (a[0] + d[0])) / 2;
    const dy = ((b[1] + c[1]) - (a[1] + d[1])) / 2;
    const length = Math.hypot(dx, dy);
    if (length < 1) return;

    // Some linear codes are localized to a single scanline.
    const height = Math.max(Math.hypot(a[0] - d[0], a[1] - d[1]), Math.hypot(b[0] - c[0], b[1] - c[1]));
    const pad = Math.max((18 - height) / 2, 0);
    const corners = points.map(([x, y], index) => {
      const offset = index < 2 ? -pad : pad;
      return [x - dy * offset / length, y + dx * offset / length];
    });
    corners.forEach(([x, y], index) => {
      const [px, py] = corners[(index + 3) % 4];
      const [nx, ny] = corners[(index + 1) % 4];
      const prevLength = Math.hypot(px - x, py - y);
      const nextLength = Math.hypot(nx - x, ny - y);
      const arm = Math.min(20, prevLength / 3, nextLength / 3);
      if (arm < 1) return;
      const endX = x + (nx - x) * arm / nextLength;
      const endY = y + (ny - y) * arm / nextLength;
      path.moveTo(x + (px - x) * arm / prevLength, y + (py - y) * arm / prevLength);
      path.arcTo(x, y, endX, endY, Math.min(5, arm / 2));
      path.lineTo(endX, endY);
    });
  }

  function drawScanOverlay(slot) {
    const canvas = document.getElementById(`cam${slot}ScanOverlay`);
    const { width, height } = canvas.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    const pixelsWide = Math.round(width * dpr);
    const pixelsHigh = Math.round(height * dpr);
    if (canvas.width !== pixelsWide) canvas.width = pixelsWide;
    if (canvas.height !== pixelsHigh) canvas.height = pixelsHigh;
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);

    const overlay = scans[slot].overlay;
    if (!overlay?.frame_size || !width || !height) return;
    const [frameWidth, frameHeight] = overlay.frame_size;
    const scale = Math.min(width / frameWidth, height / frameHeight);
    const left = (width - frameWidth * scale) / 2;
    const top = (height - frameHeight * scale) / 2;
    const path = new Path2D();
    for (const { bbox } of overlay.codes) {
      if (bbox?.length !== 4) continue;
      addScanCorners(path, bbox.map(([x, y]) => [left + x * scale, top + y * scale]));
    }
    ctx.lineCap = "round";
    ctx.lineWidth = 6;
    ctx.strokeStyle = "rgba(2, 6, 23, .85)";
    ctx.stroke(path);
    ctx.lineWidth = 3;
    ctx.strokeStyle = "#4ade80";
    ctx.stroke(path);
  }

  function renderCodes(slot, codes) {
    const list = document.getElementById("cam" + slot + "ScanResults");
    list.replaceChildren(...codes.map(code => {
      const item = document.createElement("li");
      const header = document.createElement("div");
      header.className = "card-head";
      const tracking = document.createElement("strong");
      tracking.textContent = code.tracking_code ? "Mã vận đơn · " + code.tracking_code : "Chưa có mã vận đơn";
      const zone = document.createElement("span");
      setZoneBadge(zone, code.zone);
      header.append(tracking, zone);
      const shipment = code.shipment || {};
      const kind = code.type === "QR" ? "QR" : "Mã vạch";
      const fields = [
        ["Loại mã", code.symbology && code.symbology !== kind ? kind + " · " + code.symbology : kind],
        ["Người gửi", shipment.sender_name],
        ["Shop", shipment.shop],
        ["Người nhận", shipment.recipient_name],
        ["Địa chỉ giao", shipment.address],
        ["Tỉnh/thành nhận", shipment.province],
        ["Khối lượng", shipment.weight_g == null ? "" : shipment.weight_g + " g"],
      ];
      const details = document.createElement("dl");
      details.className = "shipment-details";
      for (const [name, value] of fields) {
        if (!value) continue;
        const term = document.createElement("dt");
        const definition = document.createElement("dd");
        term.textContent = name;
        definition.textContent = value;
        details.append(term, definition);
      }
      const raw = document.createElement("details");
      const summary = document.createElement("summary");
      summary.textContent = "Xem mã thô";
      const payload = document.createElement("code");
      payload.textContent = code.payload;
      raw.append(summary, payload);
      item.append(header, details, raw);
      return item;
    }));
  }

  function showScanMiss(slot, state) {
    if (state.overlay && performance.now() - state.lastReadAt < SCAN_MISS_GRACE) return;
    setScanStatus(slot, state.signature ? "Đang tìm mã · Kết quả gần nhất" : "Đưa QR hoặc mã vạch vào khung hình.");
  }

  function stabilizeCorners(previous, current) {
    if (!previous?.frame_size || !current.frame_size ||
        previous.frame_size.some((size, index) => size !== current.frame_size[index])) return current;

    const maxDrift = current.frame_size[0] / 100;
    const codes = current.codes.map((code, index) => {
      const last = previous.codes[index];
      if (!last || last.payload !== code.payload || last.symbology !== code.symbology ||
          code.bbox?.length !== 4 || last.bbox?.length !== 4) return code;
      const drifted = code.bbox.some(([x, y], corner) => {
        const [lastX, lastY] = last.bbox[corner];
        return Math.hypot(x - lastX, y - lastY) > maxDrift;
      });
      if (drifted) return code;
      const bbox = code.bbox.map((point, corner) =>
        point.map((value, axis) => value * 0.7 + last.bbox[corner][axis] * 0.3)
      );
      return { ...code, bbox };
    });
    return { ...current, codes };
  }

  async function scanCam(slot) {
    const state = scans[slot];
    if (ui("cameraTest").hidden || state.pending || document.hidden || performance.now() < (state.retryAt ?? 0)) return;
    state.pending = true;
    try {
      const query = state.frameTime ? `?after=${state.frameTime}` : "";
      const response = await fetch(`/api/cam/${slot}/scan${query}`, { cache: "no-store" });
      if (scans[slot] !== state) return;
      if (!response.ok) {
        state.retryAt = performance.now() + SCAN_IDLE_INTERVAL;
        const message = response.status === 404
          ? "API quét chưa được nạp. Hãy khởi động lại test server."
          : `API quét trả lỗi HTTP ${response.status}.`;
        setScanStatus(slot, message);
        return;
      }
      const data = await response.json();
      if (scans[slot] !== state) return;
      if (data.status === "unchanged") {
        if (state.missing) showScanMiss(slot, state);
        return;
      }
      if (data.status === "offline") {
        state.retryAt = performance.now() + SCAN_IDLE_INTERVAL;
        setScanStatus(slot, state.signature ? "Camera chưa có khung hình · Kết quả gần nhất" : "Camera chưa có khung hình.");
        return;
      }

      state.frameTime = data.frame_time;
      state.missing = data.codes.length === 0;
      if (state.missing) {
        showScanMiss(slot, state);
        return;
      }

      state.lastReadAt = performance.now();
      const signature = JSON.stringify(data.codes, (key, value) => key === "bbox" ? undefined : value);
      if (state.signature !== signature) {
        renderCodes(slot, data.codes);
        state.signature = signature;
      }
      state.overlay = stabilizeCorners(state.overlay, data);
      drawScanOverlay(slot);
      setScanStatus(slot, `✓ Đã đọc ${data.codes.length} mã`, true);
    } catch (error) {
      state.retryAt = performance.now() + SCAN_IDLE_INTERVAL;
      if (scans[slot] === state) setScanStatus(slot, "Không nhận được phản hồi hợp lệ từ API quét.");
    } finally {
      state.pending = false;
    }
  }

  async function selectCam(slot, uid) {
    const state = { pending: true, switching: true };
    scans[slot] = state;
    renderCodes(slot, []);
    drawScanOverlay(slot);
    setScanStatus(slot, "Đang chuyển camera…");
    try {
      const result = await post(`/api/cam/${slot}/select`, { uid });
      if (!result.ok) throw new Error(result.detail || result.error);
      if (scans[slot] === state && !ui("cameraTest").hidden) {
        const img = document.getElementById(`cam${slot}Img`);
        img.src = `/api/cam/${slot}/stream?t=${Date.now()}`;
      }
    } catch (error) {
      if (scans[slot] === state) setScanStatus(slot, error.message || "Lỗi khi chuyển camera.");
    } finally {
      state.pending = false;
      state.switching = false;
      syncCameras();
    }
  }

  const logBox = document.getElementById("logBox");
  function appendLog(entry) {
    const div = document.createElement("div");
    if (["TX", "RX", "SYS", "ERR"].includes(entry.dir)) div.classList.add("dir-" + entry.dir);
    div.textContent = `[${entry.ts}] [${entry.dir}] ${entry.msg}`;
    logBox.appendChild(div);
    while (logBox.children.length > 300) logBox.removeChild(logBox.firstChild);
    logBox.scrollTop = logBox.scrollHeight;
  }

  function clearLogs() { logBox.replaceChildren(); }

  const ui = id => document.getElementById(id);

  function syncStreams() {
    for (const slot of [0, 1]) {
      const img = ui(`cam${slot}Img`);
      if (ui("cameraTest").hidden || document.hidden) {
        img.removeAttribute("src");
      } else if (!img.hasAttribute("src")) {
        img.src = `/api/cam/${slot}/stream?t=${Date.now()}`;
        scanCam(slot);
      }
    }
  }

  function showTools() {
    const target = ui(location.hash.slice(1));
    if (target?.matches("#tools, #main") && ui("tools").querySelector("[aria-current]")) return;
    const section = target?.closest(".test-section") || ui("cameraTest");
    const all = target === ui("allTests");
    for (const panel of document.querySelectorAll(".test-section")) {
      panel.hidden = !all && panel !== section;
    }
    for (const link of ui("tools").querySelectorAll("a")) {
      if (link.hash === (all ? "#allTests" : "#" + section.id)) link.setAttribute("aria-current", "location");
      else link.removeAttribute("aria-current");
    }
    syncStreams();
    if (!ui("uartTest").hidden) logBox.scrollTop = logBox.scrollHeight;
    if (!target || all || target.matches("#tools, #main")) return;
    if (target instanceof HTMLDetailsElement) target.open = true;
    const destination = target === section ? ui("tools") : target;
    destination.scrollIntoView({ block: "start" });
  }

  ui("refreshCameras").onclick = async function () {
    this.disabled = true;
    setText("hardwareNotice", "Đang tìm camera…");
    try {
      const result = await post("/api/cam/refresh");
      if (!result.ok) throw Error(result.detail || "Không lấy được danh sách camera.");
      await syncCameras();
      setText("hardwareNotice", "Đã tìm thấy " + result.available_cameras.length + " camera.");
    } catch (error) {
      setText("hardwareNotice", error.message);
    } finally {
      this.disabled = false;
    }
  };

  function updateStatus(st = {}) {
    const live = !!st.uart_live;
    const belt = live && ["STOPPED", "RUNNING"].includes(st.belt_state) ? st.belt_state : "UNKNOWN";
    const connected = live ? "Đã nối · " + st.port
      : st.connected ? "Đã mở cổng · chờ ESP32" : "Chưa nối";
    setText("connBadge", "UART · " + connected, live ? "ok" : "err");
    setText("readyUart", connected, live ? "ok" : "err");
    setText("readyBelt", belt === "STOPPED" ? "Đã dừng · mở khóa tay"
      : belt === "RUNNING" ? "Đang chạy · khóa tay" : "Chờ xác nhận dừng · khóa tay", belt === "STOPPED" ? "ok" : "warn");
    setText("beltBadge", belt, belt === "STOPPED" ? "ok" : "warn");
    setText("beltRpm", belt === "UNKNOWN" || !Number.isFinite(st.belt_rpm) ? "—" : st.belt_rpm + " RPM");
    setText("beltSpeed", !live || st.belt_speed_pct == null ? "Chưa có lệnh đặt %" : st.belt_speed_pct + "%");
    setText("beltDirection", live && st.belt_direction === "FWD" ? "Thuận · FWD"
      : live && st.belt_direction === "REV" ? "Ngược · REV" : "—");
    ui("beltStall").hidden = !(live && st.belt_stalled);
    setText("beltGate", live ? "" : "Kết nối ESP32 và chờ phản hồi UART để bật các lệnh chạy, đổi chiều và chỉnh tốc độ.");
    setText("uartGate", live ? "" : "Chọn cổng serial và kết nối. Dùng PING để kiểm tra phản hồi sau khi mở cổng.");

    const input = st.sensor_input || {};
    const fresh = live && input.status === "ready" && Date.now() / 1000 - input.at < 5;
    const event = live ? st.last_ir_event : null;
    const eventFresh = event && Date.now() / 1000 - event.at < 5;
    const known = fresh || eventFresh;
    const blocked = fresh ? input.active : event?.blocked;
    ui("irLamp").dataset.state = known ? (blocked ? "blocked" : "clear") : "waiting";
    setText("irBadge", known ? (blocked ? "Có vật" : "Trống") : "Chờ dữ liệu", known ? (blocked ? "warn" : "ok") : "");
    setText("irGpio", fresh ? String(input.gpio ?? "—") : "—");
    setText("irLevel", fresh ? input.level : live && input.status === "unsupported" ? "Firmware chưa hỗ trợ" : "—");
    setText("irEvent", event ? (event.blocked ? "BLOCK · Có vật" : "CLEAR · Trống") + " · " +
      new Date(event.at * 1000).toLocaleTimeString("vi-VN") : "Chưa nhận sự kiện");

    const select = ui("portSelect");
    const ports = st.available_ports || [];
    if (JSON.stringify(ports) !== select.dataset.ports) {
      const current = select.value || st.port;
      select.replaceChildren(...(ports.length ? ports.map(port => new Option(port, port)) : [new Option("Chưa có cổng", "")]));
      if (ports.includes(current)) select.value = current;
      select.dataset.ports = JSON.stringify(ports);
    }
    setPortsAvailable(ports.length > 0);
    setOnline(live);
    const safeSerial = { ...st, belt_state: belt };
    bridge.updateArmHardware?.(safeSerial);
    bridge.updateSampleHardware?.(safeSerial);
    bridge.updatePickHardware?.(safeSerial);
  }

  let camParallelMode = false;
  let statusPending = false;
  async function toggleCamMode() {
    const button = ui("modeBtn");
    button.disabled = true;
    try {
      const result = await post("/api/cam/mode", { parallel: !camParallelMode });
      if (!result.ok) throw new Error(result.detail || "Không đổi được chế độ camera.");
      await syncCameras();
    } catch (error) {
      setText("hardwareNotice", error.message);
    } finally {
      button.disabled = false;
    }
  }

  async function syncCameras() {
    if (statusPending) return;
    statusPending = true;
    try {
      const response = await fetch("/api/status", { cache: "no-store" });
      if (!response.ok) throw new Error();
      const data = await response.json();
      updateStatus(data.serial);
      camParallelMode = !!data.cam_parallel_mode;
      const button = ui("modeBtn");
      const sharedMode = data.camera_provider === "opencv" ? "Giảm tải USB" : "Luân phiên";
      button.textContent = "Chế độ · " + (camParallelMode ? "Song song" : sharedMode);
      button.setAttribute("aria-pressed", String(camParallelMode));
      const cameras = data.available_cameras || [];
      bridge.updatePickCameras?.(data.cameras, data.parcel_obb_ready);
      bridge.updatePickTestStatus?.(data.pick_test, data.pick_auto);
      [0, 1].forEach(slot => {
        const info = data.cameras[String(slot)];
        const badge = ui("cam" + slot + "Fps");
        const cameraStatus = info?.active ? "Đang chạy · " + info.fps + " FPS" : "Chưa có hình";
        setText(badge.id, cameraStatus, info?.active ? "ok" : "err");
        badge.title = info?.error || "";
        if (slot === 0) {
          setText("readyCamera", cameraStatus, info?.active ? "ok" : "err");
          bridge.updatePickCamera?.(info);
        }
        const select = ui("cam" + slot + "Select");
        const signature = JSON.stringify(cameras);
        if (select.dataset.cameras !== signature) {
          select.replaceChildren(new Option("Tắt camera", ""), ...cameras.map(camera => {
            const label = data.camera_provider === "opencv"
              ? camera.name + " (" + camera.model + ")"
              : (camera.is_usb ? "[USB] " : "[Mac] ") + camera.name + " (" + camera.uid.slice(-6) + ")";
            return new Option(label, camera.uid);
          }));
          select.dataset.cameras = signature;
          select.value = info?.uid || "";
        } else if (!scans[slot].switching && document.activeElement !== select && select.value !== (info?.uid || "")) {
          select.value = info?.uid || "";
        }
      });
    } catch {
      updateStatus();
      setText("readyCamera", "Chưa nhận trạng thái", "warn");
      bridge.updatePickCamera?.(null);
    } finally {
      statusPending = false;
    }
  }
  bridge.syncConsoleStatus = syncCameras;

  function connectWS() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws/logs`);
    ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.type === "init") {
        clearLogs();
        (msg.logs || []).forEach(appendLog);
        updateStatus(msg.status);
        syncStreams();
        syncCameras();
      } else if (msg.type === "log") {
        appendLog(msg.data);
        updateStatus(msg.status);
      }
    };
    ws.onclose = () => setTimeout(connectWS, 1500);
  }

  window.addEventListener("hashchange", showTools);
  document.addEventListener("visibilitychange", syncStreams);
  showTools();
  connectWS();
  syncCameras();
  [0, 1].forEach(slot => {
    const overlay = ui(`cam${slot}ScanOverlay`);
    new ResizeObserver(() => drawScanOverlay(slot)).observe(overlay);
  });
  const header = document.querySelector(".site-head");
  new ResizeObserver(() => {
    document.documentElement.style.setProperty("--scroll-offset", header.offsetHeight + 12 + "px");
  }).observe(header);
  setInterval(syncCameras, 2000);
  setInterval(() => [0, 1].forEach(scanCam), SCAN_INTERVAL);
  return { connectPort, systemEstop, toggleCamMode, selectCam, sendCmd, runHardware, setBeltSpeed, clearLogs, sendCustomCmd };
}
