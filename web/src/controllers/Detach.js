export function setupDetach() {
  const el = id => document.getElementById(id);
  const videoImg = el("videoImg");
  const canvas = el("overlayCanvas");
  const slotSelect = el("slotSelect");
  const detectorSelect = el("detectorSelect");
  const confirmSelect = el("confirmSelect");
  const attemptsSelect = el("attemptsSelect");
  const trackerToggle = el("trackerToggle");
  const liveBtn = el("liveBtn");
  const snapBtn = el("snapBtn");
  const resetBtn = el("resetBtn");
  const copyJsonBtn = el("copyJsonBtn");

  const ZONE_COLORS = {
    BAC: "#60a5fa",
    TRUNG: "#ffd270",
    NAM: "#5ee9ad",
    ERROR: "#ff8e96",
  };
  const REASON_LABELS = {
    DECODED_QR: "Đã gán từ QR Code",
    DECODED_BARCODE: "Đã gán từ Mã vạch",
    DAMAGED: "Hàng lỗi (móp/rách)",
    CONFLICT_CODES: "Xung đột nhiều mã trên cùng vật",
    UNREADABLE: "Chưa đọc được mã trên vật",
    INVALID_ZONE: "Mã không thuộc khay hợp lệ",
  };

  let slot = 0;
  let liveMode = true;
  let pending = false;
  let generation = 0;

  function clearFrame() {
    generation++;
    lastFrameTime = null;
    lastResult = null;
    selectedTrackId = null;
    renderCards({});
    drawOverlay();
  }

  let lastFrameTime = null;
  let lastResult = null;
  let selectedTrackId = null;

  function setStatus(text, tone = "") {
    const node = el("statusLine");
    node.textContent = text;
    node.className = "status-line" + (tone ? " " + tone : "");
  }

  function refreshStreamSrc() {
    if (!liveMode) return;
    videoImg.src = `/api/cam/${slot}/stream?t=${Date.now()}`;
    el("streamModeBadge").textContent = `Trực tiếp · Camera ${slot + 1}`;
  }

  function frameTransform() {
    const rect = canvas.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    const cw = Math.round(rect.width * dpr);
    const ch = Math.round(rect.height * dpr);
    if (canvas.width !== cw) canvas.width = cw;
    if (canvas.height !== ch) canvas.height = ch;
    const [fw, fh] = lastResult?.frame_size || [640, 480];
    const scale = Math.min(rect.width / fw, rect.height / fh);
    const left = (rect.width - fw * scale) / 2;
    const top = (rect.height - fh * scale) / 2;
    return { dpr, width: rect.width, height: rect.height, fw, fh, scale, left, top };
  }

  function drawOverlay() {
    const tf = frameTransform();
    const ctx = canvas.getContext("2d");
    ctx.setTransform(tf.dpr, 0, 0, tf.dpr, 0, 0);
    ctx.clearRect(0, 0, tf.width, tf.height);
    if (!lastResult || lastResult.status !== "ready") return;
    if (!liveMode && !videoImg.src.startsWith("data:")) return;

    const mapPt = ([x, y]) => [tf.left + x * tf.scale, tf.top + y * tf.scale];

    function strokePoly(pts, color, lineWidth = 2.5, fill = null, dashed = false) {
      if (!pts?.length) return;
      ctx.save();
      ctx.beginPath();
      const first = mapPt(pts[0]);
      ctx.moveTo(first[0], first[1]);
      for (const p of pts.slice(1)) {
        const [mx, my] = mapPt(p);
        ctx.lineTo(mx, my);
      }
      ctx.closePath();
      if (fill) {
        ctx.fillStyle = fill;
        ctx.fill();
      }
      if (dashed) ctx.setLineDash([6, 4]);
      ctx.strokeStyle = color;
      ctx.lineWidth = lineWidth;
      ctx.stroke();
      ctx.restore();
    }

    for (const obj of lastResult.objects || []) {
      const color = ZONE_COLORS[obj.zone] || "#94a3b8";
      const isSelected = obj.track_id === selectedTrackId;

      // Subtle dashed axis-aligned bbox
      if (obj.bbox) {
        const [x1, y1, x2, y2] = obj.bbox;
        strokePoly([[x1, y1], [x2, y1], [x2, y2], [x1, y2]], color + "88", 1.2, null, true);
      }

      // Rotated OBB polygon
      if (obj.obb?.length === 4) {
        strokePoly(obj.obb, color, isSelected ? 3.5 : 2.4, isSelected ? color + "24" : color + "12", obj.partial);
      }

      // Live QR / Barcode detection boxes (kept visible even AFTER parcel info is locked!)
      const graspPt = obj.top_center_px || obj.center_px;
      const qrBoxes = (obj.live_code_boxes && obj.live_code_boxes.length)
        ? obj.live_code_boxes
        : (obj.codes || []).filter(c => c.bbox?.length === 4).map(c => ({
            class: c.type === "QR" ? "qr_code" : "barcode",
            bbox: c.bbox,
            source: "decoded",
          }));

      for (const box of qrBoxes) {
        if (box.bbox?.length !== 4) continue;
        const isLiveObb = box.source === "live_obb";
        const qColor = isLiveObb ? "#22d3ee" : "#7ddbf4";
        strokePoly(box.bbox, qColor, isLiveObb ? 2.4 : 1.8, isLiveObb ? "rgba(34, 211, 238, 0.16)" : "rgba(125, 219, 244, 0.10)", !isLiveObb);
        const cx = box.bbox.reduce((s, p) => s + p[0], 0) / 4;
        const cy = box.bbox.reduce((s, p) => s + p[1], 0) / 4;
        if (graspPt) {
          const [a1, a2] = mapPt([cx, cy]);
          const [b1, b2] = mapPt(graspPt);
          ctx.save();
          ctx.beginPath();
          ctx.setLineDash([3, 3]);
          ctx.moveTo(a1, a2);
          ctx.lineTo(b1, b2);
          ctx.strokeStyle = qColor;
          ctx.lineWidth = 1.4;
          ctx.stroke();
          ctx.restore();
        }
        // Small live QR/Barcode corner pill proving the vision detector is actively tracking the code
        const [qx, qy] = mapPt(box.bbox[0]);
        const qTag = (box.class === "barcode" ? "BAR" : "QR") + (isLiveObb ? " LIVE" : "");
        ctx.save();
        ctx.font = "bold 10px system-ui, sans-serif";
        const qw = ctx.measureText(qTag).width + 8;
        ctx.fillStyle = "rgba(8, 22, 34, 0.85)";
        ctx.fillRect(qx, Math.max(2, qy - 14), qw, 14);
        ctx.fillStyle = qColor;
        ctx.fillText(qTag, qx + 4, Math.max(12, qy - 4));
        ctx.restore();
      }

      // Body center crosshair
      if (obj.center_px) {
        const [cx, cy] = mapPt(obj.center_px);
        ctx.save();
        ctx.strokeStyle = "#facc15";
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.moveTo(cx - 8, cy); ctx.lineTo(cx + 8, cy);
        ctx.moveTo(cx, cy - 8); ctx.lineTo(cx, cy + 8);
        ctx.stroke();
        ctx.restore();
      }

      // Bright top-face center dot
      if (obj.top_center_px) {
        const [tx, ty] = mapPt(obj.top_center_px);
        ctx.save();
        ctx.fillStyle = "#f472b6";
        ctx.beginPath();
        ctx.arc(tx, ty, 4.5, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
      }

      // Floating identification label
      const [bx1, by1] = mapPt([obj.bbox[0], obj.bbox[1]]);
      const stateIcon = obj.binding_state === "locked" ? " [KHÓA]"
        : obj.binding_state === "scanning" ? ` (${obj.decode_attempts}/${obj.max_attempts})`
        : obj.binding_state === "failed" ? " [DỪNG]"
        : "";
      const tag = `#${obj.track_id} · ${obj.zone}` +
        (obj.tracking_code ? ` · ${obj.tracking_code}` : "") + stateIcon;
      ctx.save();
      ctx.font = "bold 12px system-ui, sans-serif";
      const tw = ctx.measureText(tag).width + 14;
      const th = 22;
      const lx = Math.max(4, Math.min(tf.width - tw - 4, bx1));
      const ly = Math.max(4, by1 - th - 4);
      ctx.fillStyle = "rgba(9, 16, 29, 0.88)";
      ctx.strokeStyle = color;
      ctx.lineWidth = isSelected ? 2 : 1.2;
      ctx.beginPath();
      ctx.roundRect(lx, ly, tw, th, 6);
      ctx.fill();
      ctx.stroke();
      ctx.fillStyle = color;
      ctx.fillText(tag, lx + 7, ly + 15);
      ctx.restore();
    }

    // Unmatched codes or live code boxes outside any detected parcel
    for (const code of [...(lastResult.unmatched_codes || []), ...(lastResult.unmatched_live_boxes || [])]) {
      if (code.bbox?.length === 4) {
        strokePoly(code.bbox, "#f59e0b", 1.8, "rgba(245, 158, 11, 0.12)", true);
      }
    }
  }

  function renderCards(data) {
    copyJsonBtn.disabled = !data.summary;
    const summary = data.summary || { total: 0, locked: 0, zones: {} };
    el("kpiTotal").textContent = summary.total ?? 0;
    el("kpiLocked").textContent = `${summary.locked ?? 0}/${summary.total ?? 0}`;
    el("kpiBac").textContent = summary.zones?.BAC ?? 0;
    el("kpiTrung").textContent = summary.zones?.TRUNG ?? 0;
    el("kpiNam").textContent = summary.zones?.NAM ?? 0;
    el("kpiErr").textContent = summary.zones?.ERROR ?? 0;
    el("kpiMs").textContent = data.timing_ms
      ? `${Math.round(data.timing_ms.detect_ms)} / ${Math.round(data.timing_ms.decode_ms)} ms`
      : "—";

    const obbReady = !!data.parcel_obb_ready;
    const modelBadge = el("modelBadge");
    modelBadge.textContent = obbReady ? "YOLO-OBB: Sẵn sàng (2 Cam)" : "Chưa có mô hình YOLO-OBB";
    modelBadge.className = "badge " + (obbReady ? "ok" : "warn");

    const objects = data.objects || [];
    if (selectedTrackId != null && !objects.some(o => o.track_id === selectedTrackId)) {
      selectedTrackId = null;
    }
    el("selectedBadge").textContent = selectedTrackId != null ? `Đang chọn vật #${selectedTrackId}` : `${objects.length} vật trong khung`;

    const list = el("objectList");
    const expanded = new Set(Array.from(list.querySelectorAll("details[open]"), node => node.dataset.track));
    if (!objects.length) {
      list.innerHTML = '<li class="empty-state">Không phát hiện vật thể nào trong khung hình hiện tại.</li>';
    } else {
      list.replaceChildren(...objects.map(obj => {
        const li = document.createElement("li");
        li.className = "obj-card" + (obj.track_id === selectedTrackId ? " selected" : "");
        li.onclick = () => {
          selectedTrackId = selectedTrackId === obj.track_id ? null : obj.track_id;
          renderCards(lastResult);
          drawOverlay();
        };

        const head = document.createElement("div");
        head.className = "card-head";
        const title = document.createElement("strong");
        title.textContent = `Vật #${obj.track_id}` + (obj.tracking_code ? ` · ${obj.tracking_code}` : " · Chưa có mã");
        const badges = document.createElement("div");
        badges.className = "row";

        const zBadge = document.createElement("span");
        zBadge.className = "badge zone-" + (obj.zone || "ERROR");
        zBadge.textContent = obj.zone || "ERROR";

        const clsBadge = document.createElement("span");
        clsBadge.className = "badge " + (obj.damaged ? "err" : "ok");
        clsBadge.textContent = (obj.damaged ? "Hỏng" : "Nguyên vẹn") +
          (obj.confidence != null ? ` ${(obj.confidence * 100).toFixed(0)}%` : "");

        const srcBadge = document.createElement("span");
        if (obj.binding_state === "locked") {
          srcBadge.className = "badge cyan";
          srcBadge.textContent = `Đã khóa (${obj.confirm_count}/${obj.confirm_reads})`;
        } else if (obj.binding_state === "failed") {
          srcBadge.className = "badge err";
          srcBadge.textContent = `Dừng đọc (${obj.decode_attempts}/${obj.max_attempts})`;
        } else if (obj.binding_state === "damaged") {
          srcBadge.className = "badge err";
          srcBadge.textContent = "Khóa lỗi";
        } else {
          srcBadge.className = "badge warn";
          srcBadge.textContent = obj.partial
            ? "Chờ vào trọn khung"
            : `Đang đọc (${obj.decode_attempts}/${obj.max_attempts} · khớp ${obj.confirm_count}/${obj.confirm_reads})`;
        }

        const rescanBtn = document.createElement("button");
        rescanBtn.type = "button";
        rescanBtn.textContent = "Quét lại";
        rescanBtn.style.minHeight = "28px";
        rescanBtn.style.padding = ".15rem .55rem";
        rescanBtn.style.fontSize = ".78rem";
        rescanBtn.onclick = async e => {
          e.stopPropagation();
          await resetTracking("/api/detach/rescan/" + obj.track_id, "Đã mở khóa vật #" + obj.track_id + " để quét lại.");
        };

        badges.append(zBadge, clsBadge, srcBadge, rescanBtn);
        head.append(title, badges);

        const kv = document.createElement("dl");
        kv.className = "kv";
        const ship = obj.shipment || {};
        const codeKinds = (obj.codes || []).map(c => c.symbology || c.type).filter(Boolean).join(", ");
        const fields = [
          ["Trạng thái gán", REASON_LABELS[obj.zone_reason] || obj.zone_reason || "—"],
          ["Loại mã", codeKinds || "—"],
          ["Người gửi", ship.sender_name],
          ["Shop", ship.shop],
          ["Người nhận", ship.recipient_name],
          ["Địa chỉ", ship.address],
          ["Tỉnh/thành", ship.province],
          ["Khối lượng", ship.weight_g != null ? ship.weight_g + " g" : ""],
        ];
        for (const [k, v] of fields) {
          if (!v) continue;
          const dt = document.createElement("dt"); dt.textContent = k;
          const dd = document.createElement("dd"); dd.textContent = v;
          kv.append(dt, dd);
        }

        const coords = document.createElement("div");
        coords.className = "coords-bar";
        const fmtPt = pt => pt ? `(${pt[0].toFixed(0)}, ${pt[1].toFixed(0)})` : "—";
        coords.innerHTML =
          `<span>Tâm thân: <b>${fmtPt(obj.center_px)} px</b></span>` +
          `<span>Nắp sáng: <b>${fmtPt(obj.top_center_px)} px</b></span>` +
          `<span>Góc OBB: <b>${obj.angle_deg != null ? obj.angle_deg.toFixed(1) + "°" : "—"}</b></span>` +
          (obj.xy_mm ? `<span>Thực: <b>(${obj.xy_mm[0]}, ${obj.xy_mm[1]}) mm</b></span>` : "") +
          `<span>Track: <b>${obj.stable_frames || 1} khung</b></span>`;

        li.append(head, kv, coords);

        if (obj.codes?.length) {
          const det = document.createElement("details");
          det.className = "box";
          det.dataset.track = String(obj.track_id);
          det.open = expanded.has(det.dataset.track);
          det.onclick = e => e.stopPropagation();
          const sum = document.createElement("summary");
          sum.textContent = `Chi tiết ${obj.codes.length} mã đã gán cho vật #${obj.track_id}`;
          const pre = document.createElement("pre");
          pre.className = "json-view";
          pre.textContent = JSON.stringify(obj.codes, null, 2);
          det.append(sum, pre);
          li.append(det);
        }
        return li;
      }));
    }

    const unmatched = data.unmatched_codes || [];
    el("unmatchedWrap").hidden = unmatched.length === 0;
    if (unmatched.length) {
      el("unmatchedList").replaceChildren(...unmatched.map(code => {
        const li = document.createElement("li");
        li.className = "obj-card";
        li.textContent = `${code.symbology || code.type} · ${code.tracking_code || code.payload} (${code.zone})`;
        return li;
      }));
    }

    const cleanJson = { ...data };
    delete cleanJson.jpeg;
    el("jsonPreview").textContent = JSON.stringify(cleanJson, null, 2);
  }

  function buildDetachParams(includeAfter = false) {
    const params = new URLSearchParams({
      slot: String(slot),
      detector: detectorSelect.value,
      use_tracker: String(trackerToggle.checked),
      confirm_reads: confirmSelect.value,
      max_attempts: attemptsSelect.value,
    });
    if (includeAfter && lastFrameTime != null) params.set("after", String(lastFrameTime));
    return params;
  }

  async function pollDetach() {
    if (!liveMode || pending || document.hidden) return;
    pending = true;
    const version = generation;
    try {
      const res = await fetch("/api/detach/live?" + buildDetachParams(true).toString(), { cache: "no-store" });
      if (!res.ok) throw new Error("HTTP " + res.status);
      const data = await res.json();
      if (version !== generation || !liveMode) return;
      if (data.status === "unchanged") return;
      if (data.status === "offline") {
        if (lastResult) clearFrame();
        setStatus(`Camera ${slot + 1} chưa có hình. Chọn nguồn trong Thiết lập.`, "err");
        return;
      }
      lastFrameTime = data.frame_time;
      lastResult = data;
      renderCards(data);
      drawOverlay();
      setStatus(data.summary.total
        ? `Đã khóa mã cho ${data.summary.locked}/${data.summary.total} vật. Chọn vật trên ảnh để xem chi tiết.`
        : "Đang chờ bưu kiện vào khung hình.");
    } catch (err) {
      if (version === generation) setStatus("Không thể phân tích khung hình. " + err.message, "err");
    } finally {
      pending = false;
    }
  }

  async function captureSnapshot() {
    clearFrame();
    const version = generation;
    liveMode = false;
    videoImg.removeAttribute("src");
    el("streamModeBadge").textContent = "Chờ ảnh chụp";
    liveBtn.classList.remove("active");
    liveBtn.textContent = "Tiếp tục trực tiếp";
    liveBtn.setAttribute("aria-pressed", "false");
    snapBtn.disabled = true;
    setStatus("Đang chụp và phân tích khung hình…");
    try {
      const res = await fetch("/api/detach/snapshot?" + buildDetachParams(false).toString(), { cache: "no-store" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "HTTP " + res.status);
      if (version !== generation) return;
      videoImg.src = "data:image/jpeg;base64," + data.jpeg;
      await videoImg.decode();
      if (version !== generation) return;
      el("streamModeBadge").textContent = `Ảnh chụp tĩnh · Camera ${slot + 1}`;
      lastResult = data;
      renderCards(data);
      drawOverlay();
      setStatus(
        `[Snapshot] ${data.summary.total} vật · đã gán ${data.summary.bound} mã · tổng ${data.timing_ms.total_ms}ms`,
        "ok",
      );
    } catch (err) {
      if (version === generation) setStatus(err.message, "err");
    } finally {
      snapBtn.disabled = false;
    }
  }

  async function syncCamStatus() {
    try {
      const res = await fetch("/api/status", { cache: "no-store" });
      if (!res.ok) throw Error();
      const st = await res.json();
      const c = st.cameras?.[String(slot)];
      const badge = el("camBadge");
      if (c?.active) {
        badge.textContent = `Camera ${slot + 1} · ${c.fps} FPS (${c.uid.slice(-6)})`;
        badge.className = "badge ok";
      } else {
        badge.textContent = `Camera ${slot + 1} · Chưa có hình`;
        badge.className = "badge err";
      }
    } catch {
      el("camBadge").textContent = "Mất kết nối máy chủ";
      el("camBadge").className = "badge err";
    }
  }

  canvas.addEventListener("click", ev => {
    if (!lastResult?.objects?.length || (!liveMode && !videoImg.src.startsWith("data:"))) return;
    const rect = canvas.getBoundingClientRect();
    const tf = frameTransform();
    const fx = (ev.clientX - rect.left - tf.left) / tf.scale;
    const fy = (ev.clientY - rect.top - tf.top) / tf.scale;
    const hit = lastResult.objects.find(o => {
      const [x1, y1, x2, y2] = o.bbox;
      return fx >= x1 && fx <= x2 && fy >= y1 && fy <= y2;
    });
    selectedTrackId = hit ? hit.track_id : null;
    renderCards(lastResult);
    drawOverlay();
  });

  liveBtn.onclick = () => {
    generation++;
    liveMode = !liveMode;
    liveBtn.classList.toggle("active", liveMode);
    liveBtn.textContent = liveMode ? "Tạm dừng phân tích" : "Tiếp tục trực tiếp";
    liveBtn.setAttribute("aria-pressed", String(liveMode));
    if (liveMode) {
      clearFrame();
      refreshStreamSrc();
      pollDetach();
    } else {
      el("streamModeBadge").textContent = "Đã dừng phân tích";
      setStatus("Phân tích đã tạm dừng. Kết quả hiển thị thuộc khung hình trước.");
      drawOverlay();
    }
  };

  snapBtn.onclick = captureSnapshot;

  async function resetTracking(path, message) {
    const version = generation;
    try {
      const res = await fetch(path + "?slot=" + slot, { method: "POST" });
      const data = await res.json();
      if (version !== generation) return;
      if (!res.ok || data.ok === false) throw Error(data.detail || "Không đặt lại được theo dõi.");
      if (liveMode) {
        clearFrame();
        pollDetach();
      }
      setStatus(message);
    } catch (error) {
      if (version === generation) setStatus(error.message, "err");
    }
  }
  resetBtn.onclick = () => resetTracking("/api/detach/reset", "Đã đặt lại theo dõi.");

  copyJsonBtn.onclick = async () => {
    try {
      await navigator.clipboard.writeText(el("jsonPreview").textContent);
      setStatus("Đã sao chép JSON vật thể vào clipboard.", "ok");
    } catch {
      setStatus("Không thể truy cập clipboard trình duyệt.", "err");
    }
  };

  slotSelect.onchange = () => {
    slot = Number(slotSelect.value);
    syncCamStatus();
    if (!liveMode) {
      captureSnapshot();
      return;
    }
    clearFrame();
    refreshStreamSrc();
    pollDetach();
  };

  for (const setting of [detectorSelect, confirmSelect, attemptsSelect, trackerToggle]) {
    setting.onchange = () => {
      if (liveMode) {
        clearFrame();
        pollDetach();
      } else {
        captureSnapshot();
      }
    };
  }

  copyJsonBtn.disabled = true;
  new ResizeObserver(drawOverlay).observe(el("stageWrap"));
  syncCamStatus();
  setInterval(syncCamStatus, 2500);
  setInterval(pollDetach, 180);
  pollDetach();
}
