export function setupCapture() {
  const el = id => document.getElementById(id);
  const presetButtons = [el("presetCam1"), el("presetCam2"), el("presetDual")];
  const sources = ["", ""];
  let switching = false;
  let galleryRequest = 0;

  let slot = 0;
  let subcategory = "normal";
  let filterCat = "";
  let filterCam = "";
  let capturing = false;
  let burstTimer = null;
  let burstTaken = 0;
  let burstTarget = 0;
  let toastTimer = null;
  let lightboxId = null;

  const SUB_LABELS = {
    normal: "Bình thường",
    multi: "Nhiều vật",
    rotated: "Xoay góc",
    hard_light: "Chói/tối",
    damaged: "Hàng lỗi",
  };

  function setStatus(text, tone = "") {
    const node = el("statusLine");
    node.textContent = text;
    node.className = "status-line" + (tone ? " " + tone : "");
  }

  function flash(msg) {
    const f = el("flashEl");
    f.classList.add("flash");
    setTimeout(() => f.classList.remove("flash"), 130);
    const t = el("toastEl");
    t.textContent = msg;
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.hidden = true; }, 1600);
  }

  function refreshStream() {
    el("liveImg").src = `/api/cam/${slot}/stream?t=${Date.now()}`;
  }

  function updateCounts(counts) {
    if (!counts) return;
    el("kpiTotal").textContent = counts.total ?? 0;
    el("kpiEmpty").textContent = counts.empty ?? 0;
    el("kpiObject").textContent = counts.object ?? 0;
    const c1 = counts.by_camera?.cam1 || { empty: 0, object: 0 };
    const c2 = counts.by_camera?.cam2 || { empty: 0, object: 0 };
    el("kpiCam1").textContent = `${c1.empty} / ${c1.object}`;
    el("kpiCam2").textContent = `${c2.empty} / ${c2.object}`;
  }

  function renderGallery(items) {
    el("galleryCount").textContent = String(items.length);
    const grid = el("galleryGrid");
    if (!items.length) {
      grid.innerHTML = '<p class="muted" style="grid-column:1/-1;padding:1rem;text-align:center;border:1px dashed var(--border);border-radius:10px">Chưa có ảnh nào khớp bộ lọc hiện tại.</p>';
      return;
    }
    grid.replaceChildren(...items.map(item => {
      const card = document.createElement("article");
      card.className = "thumb";
      const img = document.createElement("img");
      img.src = "/api/detach-train/image/" + encodeURIComponent(item.id);
      img.alt = item.id;
      img.loading = "lazy";
      img.onclick = () => openLightbox(item);

      const meta = document.createElement("div");
      meta.className = "thumb-meta";
      const top = document.createElement("div");
      top.className = "thumb-top";
      const catBadge = document.createElement("span");
      catBadge.className = "badge " + (item.category === "empty" ? "ok" : "warn");
      catBadge.textContent = item.category === "empty" ? "TRỐNG" : (SUB_LABELS[item.subcategory] || "CÓ VẬT");
      const camTag = document.createElement("span");
      camTag.className = "badge cyan";
      camTag.textContent = (item.camera_tag || "cam").toUpperCase();
      top.append(catBadge, camTag);

      const bot = document.createElement("div");
      bot.className = "thumb-top";
      const ts = document.createElement("span");
      ts.className = "muted";
      ts.style.fontSize = ".74rem";
      ts.textContent = (item.captured_iso || "").slice(11, 19) + (item.note ? " · " + item.note : "");
      const del = document.createElement("button");
      del.type = "button";
      del.className = "thumb-del";
      del.textContent = "Xóa";
      del.onclick = () => deleteItem(item.id);
      bot.append(ts, del);

      meta.append(top, bot);
      card.append(img, meta);
      return card;
    }));
  }

  async function loadGallery() {
    const request = ++galleryRequest;
    const params = new URLSearchParams();
    if (filterCat) params.set("category", filterCat);
    if (filterCam) params.set("camera_tag", filterCam);
    try {
      const res = await fetch("/api/detach-train/list?" + params, { cache: "no-store" });
      if (!res.ok) throw Error("Không tải được thư viện ảnh.");
      const data = await res.json();
      if (request !== galleryRequest) return;
      el("storageDir").textContent = data.storage_dir;
      updateCounts(data.counts);
      renderGallery(data.items || []);
    } catch (error) {
      if (request === galleryRequest) setStatus(error.message, "err");
    }
  }

  async function captureOne(category) {
    if (capturing || switching) return false;
    capturing = true;
    el("burstStartBtn").disabled = true;
    try {
      const res = await fetch("/api/detach-train/capture", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          slot,
          category,
          subcategory: category === "empty" ? "normal" : subcategory,
          note: el("noteInput").value.trim(),
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Không chụp được ảnh.");
      updateCounts(data.counts);
      const label = category === "empty" ? "Nền trống" : `Có vật (${SUB_LABELS[data.item.subcategory] || "Bình thường"})`;
      flash(`Đã lưu ${data.item.camera_tag.toUpperCase()} · ${label} (#${data.counts.total})`);
      setStatus(`Đã lưu ${data.item.rel_path} (${Math.round(data.item.size_bytes / 1024)} KB)`, "ok");
      if (!burstTimer) await loadGallery();
      return true;
    } catch (err) {
      setStatus(err.message, "err");
      stopBurst();
      return false;
    } finally {
      capturing = false;
      el("burstStartBtn").disabled = Boolean(burstTimer) || switching;
    }
  }

  function stopBurst() {
    if (burstTimer) {
      clearTimeout(burstTimer);
      loadGallery();
      burstTimer = null;
    }
    el("burstStartBtn").disabled = capturing || switching;
    el("burstStopBtn").disabled = true;
    el("burstBadge").textContent = "Đang tắt";
    el("burstBadge").className = "badge";
  }

  async function burstStep() {
    const cat = el("burstCategory").value;
    const interval = Number(el("burstInterval").value) || 500;
    if (capturing) {
      burstTimer = setTimeout(burstStep, interval);
      return;
    }
    const timer = burstTimer;
    const ok = await captureOne(cat);
    if (!ok || timer !== burstTimer) return;
    burstTaken += 1;
    el("burstBadge").textContent = burstTarget > 0
      ? `Đang chụp ${burstTaken}/${burstTarget}`
      : `Đang chụp (${burstTaken} tấm)`;
    if (burstTarget > 0 && burstTaken >= burstTarget) {
      stopBurst();
      setStatus(`Hoàn tất chụp liên tiếp ${burstTaken} tấm (${cat === "empty" ? "TRỐNG" : "CÓ VẬT"}).`, "ok");
      return;
    }
    burstTimer = setTimeout(burstStep, interval);
  }

  el("burstStartBtn").onclick = () => {
    stopBurst();
    burstTaken = 0;
    burstTarget = Number(el("burstCount").value) || 0;
    el("burstStartBtn").disabled = true;
    el("burstStopBtn").disabled = false;
    el("burstBadge").className = "badge warn";
    el("burstBadge").textContent = burstTarget > 0 ? `Đang chụp 0/${burstTarget}` : "Đang chụp…";
    burstTimer = setTimeout(burstStep, 50);
  };
  el("burstStopBtn").onclick = stopBurst;

  async function deleteItem(id) {
    if (!confirm("Xóa ảnh " + id + "?")) return;
    try {
      const res = await fetch("/api/detach-train/item/" + encodeURIComponent(id), { method: "DELETE" });
      if (!res.ok) throw Error("Không xóa được ảnh.");
      if (lightboxId === id) closeLightbox();
      setStatus("Đã xóa ảnh " + id);
      await loadGallery();
    } catch (error) {
      setStatus(error.message, "err");
    }
  }

  function openLightbox(item) {
    lightboxId = item.id;
    el("lbTitle").textContent = `${item.id} · ${item.category === "empty" ? "TRỐNG" : SUB_LABELS[item.subcategory] || "CÓ VẬT"} · ${item.captured_iso}`;
    el("lbImg").src = "/api/detach-train/image/" + encodeURIComponent(item.id);
    el("lightbox").hidden = false;
  }
  function closeLightbox() {
    lightboxId = null;
    el("lightbox").hidden = true;
  }
  el("lbClose").onclick = closeLightbox;
  el("lbDelete").onclick = () => { if (lightboxId) deleteItem(lightboxId); };
  el("lightbox").onclick = e => { if (e.target === el("lightbox")) closeLightbox(); };

  async function postJson(url, body = {}) {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const result = await res.json();
    if (!res.ok || result.ok === false) {
      throw Error(result.detail || result.error || "Thiết bị chưa xác nhận lệnh.");
    }
    return result;
  }

  function updatePresets(st) {
    const devices = (st.available_cameras || []).filter(device => device.connected !== false);
    // Remember an inactive slot while switching between single and dual capture.
    for (const index of [0, 1]) {
      const previous = st.cameras[index]?.uid || sources[index];
      sources[index] = devices.some(device => device.uid === previous) ? previous : "";
    }
    for (const index of [0, 1]) {
      if (!sources[index] || (sources[0] === sources[1] && !st.cameras[index].uid)) {
        sources[index] = devices.find(device => !sources.includes(device.uid))?.uid || "";
      }
    }
    for (const [index, button] of presetButtons.entries()) {
      const available = index === 2 ? sources.every(Boolean) : Boolean(sources[index]);
      button.disabled = !available || switching || Boolean(st.pick_auto?.active || st.pick_test?.running);
      button.title = available ? "" : "Chọn nguồn camera trong Thiết lập.";
      const selected = index === 2 ? st.cameras[0].uid && st.cameras[1].uid
        : st.cameras[index].uid && !st.cameras[1 - index].uid;
      button.classList.toggle("active", Boolean(selected));
      button.setAttribute("aria-pressed", String(Boolean(selected)));
    }
  }

  async function switchPreset(mode) {
    if (switching) return;
    if (capturing) {
      setStatus("Chờ lưu xong ảnh trước khi đổi nguồn.");
      return;
    }
    switching = true;
    stopBurst();
    presetButtons.forEach(button => { button.disabled = true; });
    el("slotSelect").disabled = true;
    setStatus("Đang chuyển camera…");
    try {
      const uids = [mode === "cam2" ? "" : sources[0], mode === "cam1" ? "" : sources[1]];
      await postJson("/api/cam/mode", { parallel: mode !== "dual", uids });
      if (mode !== "dual") slot = mode === "cam1" ? 0 : 1;
      el("slotSelect").value = String(slot);
      refreshStream();
      setStatus("Đã chuyển nguồn. Đang chờ hình ảnh.");
    } catch (err) {
      setStatus(err.message, "err");
    } finally {
      switching = false;
      el("burstStartBtn").disabled = false;
      el("slotSelect").disabled = false;
      syncStatus();
    }
  }

  el("presetCam1").onclick = () => switchPreset("cam1");
  el("presetCam2").onclick = () => switchPreset("cam2");
  el("presetDual").onclick = () => switchPreset("dual");

  async function control(url, message) {
    try {
      await postJson(url);
      setStatus(message, "ok");
    } catch (error) {
      setStatus(error.message, "err");
    }
    syncStatus();
  }

  el("beltStartBtn").onclick = () => control("/api/belt/start", "Đã gửi lệnh chạy băng chuyền.");
  el("beltStopBtn").onclick = () => control("/api/belt/stop", "Đã gửi lệnh dừng băng chuyền.");
  el("captureStop").onclick = () => {
    stopBurst();
    control("/api/system/estop", "Đã gửi lệnh dừng khẩn cấp.");
  };

  el("capEmptyBtn").onclick = () => captureOne("empty");
  el("capObjectBtn").onclick = () => captureOne("object");
  el("refreshBtn").onclick = loadGallery;
  el("clearFilterBtn").onclick = async () => {
    const desc = (filterCat || "tất cả loại") + " · " + (filterCam || "mọi camera");
    if (!window.confirm(`Xóa toàn bộ ảnh đang lọc (${desc})?`)) return;
    const params = new URLSearchParams();
    if (filterCat) params.set("category", filterCat);
    if (filterCam) params.set("camera_tag", filterCam);
    try {
      const res = await fetch("/api/detach-train/clear?" + params, { method: "DELETE" });
      const data = await res.json();
      if (!res.ok) throw Error(data.detail || "Không xóa được ảnh.");
      setStatus(`Đã xóa ${data.removed} ảnh.`);
      await loadGallery();
    } catch (error) {
      setStatus(error.message, "err");
    }
  };

  el("slotSelect").onchange = () => {
    stopBurst();
    slot = Number(el("slotSelect").value) || 0;
    refreshStream();
    syncStatus();
  };

  el("subcatGroup").querySelectorAll("button").forEach(btn => {
    btn.onclick = () => {
      subcategory = btn.dataset.sub;
      el("subcatGroup").querySelectorAll("button").forEach(b => b.classList.toggle("active", b === btn));
    };
  });

  el("filterCatGroup").querySelectorAll("button").forEach(btn => {
    btn.onclick = () => {
      filterCat = btn.dataset.fcat;
      el("filterCatGroup").querySelectorAll("button").forEach(b => b.classList.toggle("active", b === btn));
      loadGallery();
    };
  });

  el("filterCamGroup").querySelectorAll("button").forEach(btn => {
    btn.onclick = () => {
      filterCam = btn.dataset.fcam;
      el("filterCamGroup").querySelectorAll("button").forEach(b => b.classList.toggle("active", b === btn));
      loadGallery();
    };
  });

  document.addEventListener("keydown", ev => {
    if (ev.repeat || ev.ctrlKey || ev.altKey || ev.metaKey) return;
    if (ev.key !== "Escape" && (lightboxId || ev.target.matches("input, textarea, select"))) return;
    if (ev.key === " " && ev.target.matches("button, a")) return;
    if (ev.key === "Escape") {
      if (!el("lightbox").hidden) closeLightbox();
      else stopBurst();
    } else if (ev.key.toLowerCase() === "e") {
      ev.preventDefault();
      captureOne("empty");
    } else if (ev.key.toLowerCase() === "o" || ev.key === " ") {
      ev.preventDefault();
      captureOne("object");
    }
  });

  let statusRequest = 0;
  async function syncStatus() {
    const request = ++statusRequest;
    try {
      const res = await fetch("/api/status", { cache: "no-store" });
      if (!res.ok) throw Error();
      const st = await res.json();
      if (request !== statusRequest) return;
      updatePresets(st);
      el("beltStartBtn").disabled = !st.serial?.uart_live || st.pick_auto?.active || st.pick_test?.running;
      const c = st.cameras?.[String(slot)];
      const camB = el("camBadge");
      if (c?.active) {
        camB.textContent = `Cam ${slot + 1} · ${c.fps} FPS (${c.uid.slice(-6)})`;
        camB.className = "badge ok";
      } else {
        camB.textContent = `Camera ${slot + 1} · Chưa có hình`;
        camB.className = "badge err";
      }
      const belt = st.serial?.uart_live ? st.serial.belt_state : "UNKNOWN";
      const beltB = el("beltBadge");
      beltB.textContent = belt === "STOPPED" ? "Băng đã dừng" : belt === "RUNNING" ? "Băng đang chạy" : "Chờ ESP32";
      beltB.className = "badge " + (belt === "STOPPED" ? "ok" : "warn");
    } catch {
      if (request !== statusRequest) return;
      el("beltStartBtn").disabled = true;
      presetButtons.forEach(button => { button.disabled = true; });
      el("camBadge").textContent = "Mất kết nối máy chủ";
      el("camBadge").className = "badge err";
      el("beltBadge").textContent = "Chưa rõ trạng thái băng";
      el("beltBadge").className = "badge warn";
    }
  }

  presetButtons.forEach(button => { button.disabled = true; });
  loadGallery();
  syncStatus();
  setInterval(syncStatus, 2500);
}
