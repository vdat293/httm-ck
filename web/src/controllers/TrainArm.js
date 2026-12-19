export function setupTrainArm() {
  const $ = (id) => document.getElementById(id);
  const camera = $("camera"),
    canvas = $("map"),
    ctx = canvas.getContext("2d");
  let current,
    config,
    library,
    observed,
    view,
    preview,
    busy = false,
    generation = 0,
    clickId = 0;
  let nextCheck = 0,
    nextMap = 0,
    mapKey = "",
    historyKey = "",
    journal = null,
    before = null,
    nextHistory = 0,
    loadingHistory = false,
    updating = false,
    dialogEntry = null,
    dialogRating = "";
  async function api(path, method = "GET", body = undefined) {
    const opts = {
      method,
      cache: "no-store",
      signal: AbortSignal.timeout(4500),
    };
    if (body !== undefined) {
      opts.headers = { "Content-Type": "application/json" };
      opts.body = JSON.stringify(body);
    }
    const response = await fetch("/api/" + path, opts);
    const result = await response.json();
    if (!response.ok || result.ok === false) throw Error(result.detail || "Máy chủ chưa xác nhận.");
    return result;
  }
  function formatDelta(delta) {
    if (!Array.isArray(delta)) return "";
    return delta
      .map((v, i) => (v ? `S${i} ${v > 0 ? "+" : ""}${v}°` : ""))
      .filter(Boolean)
      .join(", ");
  }
  function label(id, text, style = "dim") {
    $(id).textContent = text;
    $(id).className = style;
  }
  function pointText(p) {
    return "(" + p.map(Math.round).join(", ") + ")";
  }
  function align() {
    const image = $("image");
    image.style.transform = "none";
    if (!view?.matrix || !image.clientWidth) return;
    const [[a, b, c], [d, e, f], [g, h, k]] = view.matrix;
    const s = image.clientWidth / 640;
    image.style.transform =
      "matrix3d(" + [a, d, 0, g / s, b, e, 0, h / s, 0, 0, 1, 0, c * s, f * s, 0, k].join(",") + ")";
  }
  window.addEventListener("resize", align);
  function draw(center, prediction) {
    ctx.clearRect(0, 0, 640, 480);
    const mesh = library?.auto;
    if (!mesh || !view?.matrix || !current?.cameras[camera.value]?.active) return;
    ctx.save();
    ctx.setLineDash([5, 4]);
    ctx.strokeStyle = "#cbb1ff";
    ctx.fillStyle = "#b892ff20";
    ctx.lineWidth = 1.6;
    ctx.beginPath();
    for (const outline of mesh.extension || []) {
      outline.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));
      ctx.closePath();
    }
    ctx.fill("evenodd");
    ctx.stroke();
    ctx.restore();
    ctx.strokeStyle = "#59f2c8";
    ctx.fillStyle = "#42edbf38";
    ctx.lineWidth = 1.6;
    for (const tri of mesh.triangles) {
      ctx.beginPath();
      tri.forEach((index, i) =>
        i ? ctx.lineTo(...mesh.vertices[index]) : ctx.moveTo(...mesh.vertices[index]),
      );
      ctx.closePath();
      ctx.fill();
      ctx.stroke();
    }
    if (mesh.row.length) {
      ctx.beginPath();
      ctx.lineWidth = 16;
      ctx.strokeStyle = "#59f2c86b";
      ctx.lineCap = "round";
      mesh.row.forEach((p, i) => (i ? ctx.lineTo(...p) : ctx.moveTo(...p)));
      ctx.stroke();
    }
    for (const p of library.points.filter((p) => p.trial)) {
      const [x, y] = p.center_px,
        learned = p.trial.source === "auto";
      ctx.save();
      ctx.translate(x, y);
      ctx.beginPath();
      if (learned) {
        ctx.rotate(Math.PI / 4);
        ctx.rect(-4, -4, 8, 8);
      } else ctx.arc(0, 0, 4.5, 0, Math.PI * 2);
      ctx.fillStyle = learned ? "#ffcd76" : "#8acaff";
      ctx.fill();
      ctx.lineWidth = 1.6;
      ctx.strokeStyle = prediction?.samples?.includes(p.id) ? "white" : "#102439";
      ctx.stroke();
      ctx.restore();
    }
    ctx.save();
    ctx.lineWidth = 2;
    for (const entry of journal?.entries || []) {
      const [x, y] = entry.center;
      const rating = entry.review?.rating;
      if (rating === "good") {
        ctx.strokeStyle = "#54e5be";
        ctx.beginPath();
        ctx.arc(x, y, 7, 0, Math.PI * 2);
        ctx.stroke();
      } else if (rating === "needs_tune") {
        ctx.strokeStyle = "#ffcd76";
        ctx.beginPath();
        ctx.arc(x, y, 7, 0, Math.PI * 2);
        ctx.stroke();
      } else if (rating === "bad" || entry.feedback === -1) {
        ctx.strokeStyle = "#ff8593";
        ctx.beginPath();
        ctx.moveTo(x - 5, y - 5);
        ctx.lineTo(x + 5, y + 5);
        ctx.moveTo(x - 5, y + 5);
        ctx.lineTo(x + 5, y - 5);
        ctx.stroke();
      }
    }
    ctx.restore();
    if (!center) return;
    const [x, y] = center;
    ctx.save();
    ctx.shadowColor = "black";
    ctx.shadowBlur = 4;
    ctx.lineWidth = 2;
    ctx.strokeStyle = "#ffdb76";
    ctx.beginPath();
    ctx.arc(x, y, 11, 0, Math.PI * 2);
    ctx.moveTo(x - 18, y);
    ctx.lineTo(x + 18, y);
    ctx.moveTo(x, y - 18);
    ctx.lineTo(x, y + 18);
    ctx.stroke();
    ctx.restore();
  }
  function showMap(data) {
    library = data;
    if (data.view) view = data.view;
    const points = data.points.filter((p) => p.trial);
    $("total").textContent = points.length;
    $("learned").textContent = points.filter((p) => p.trial.source === "auto").length;
    $("cells").textContent = data.auto?.triangles.length || 0;
    const key = JSON.stringify(points.map((p) => p.id));
    if (key === mapKey) return;
    mapKey = key;
    $("points").replaceChildren();
    for (const p of points.slice().reverse()) {
      const row = $("points").insertRow(),
        link = document.createElement("a");
      link.href = "/api/teach/" + encodeURIComponent(p.id) + "/image";
      link.textContent = "#" + (data.points.indexOf(p) + 1);
      link.target = "_blank";
      link.rel = "noopener";
      row.dataset.key = p.id;
      row.insertCell().append(link);
      for (const text of [
        pointText(p.center_px),
        p.pose.join(" "),
        p.trial.lift_pose?.join(" ") || "—",
        p.trial.source === "auto" ? "Tự động" : p.trial.source === "reviewed" ? "Duyệt chuẩn" : "Dạy tay",
      ])
        row.insertCell().textContent = text;
    }
    if (!points.length) $("points").insertRow().insertCell().textContent = "Chưa có điểm gắp và nâng.";
  }
  async function loadHistory() {
    if (loadingHistory || Date.now() < nextHistory) return;
    loadingHistory = true;
    const v = generation, cursor = before;
    try {
      const data = await api("train-tay/history?slot=" + camera.value + (cursor ? "&before=" + cursor : ""));
      if (v !== generation || cursor !== before) return;
      journal = data;
      const c = data.counts,
        rc = data.review_counts || {};
      $("counts").textContent = [`${c.success || 0} thành công`, `${c.failed || 0} thất bại`,
        `${c.interrupted || 0} bị dừng`, `${c.unverified || 0} chưa xác minh`].join(" · ");
      $("reviewCounts").textContent = [
        `Đánh giá thực tế: ${rc.good || 0} đạt chuẩn`,
        `${rc.needs_tune || 0} chưa đủ tốt`,
        `${rc.bad || 0} không đạt`,
        `${rc.unreviewed || 0} chưa đánh giá`,
      ].join(" · ");
      $("older").hidden = !data.next;
      $("latest").hidden = !before;
      const key = JSON.stringify(data.entries);
      if (key === historyKey) return;
      historyKey = key;
      nextMap = 0;
      const list = $("history");
      list.replaceChildren();
      list.scrollTop = 0;
      if (!data.entries.length) list.textContent = "Chưa có lượt gắp cho camera này.";
      const names = { success: "Thành công", failed: "Thất bại", interrupted: "Đã dừng",
                      unverified: "Chưa rõ", pending: "Đang gắp" };
      const reviewLabels = { good: ["Đạt chuẩn", "good"], needs_tune: ["Chưa đủ tốt", "tune"], bad: ["Không đạt", "bad"] };
      const stageLabels = { preclose: "trước khi đóng kẹp", grip: "lúc kẹp", lift: "lúc nâng", after: "cuối chu trình", before: "trước gắp" };
      for (const entry of data.entries) {
        const li = document.createElement("li");
        const missingPreclose = entry.capture_mode === "preclose" && !entry.photos.includes("confirm");
        if (!entry.has_photo || missingPreclose) li.className = "no-photo";
        if (entry.has_photo && !missingPreclose) {
          const img = document.createElement("img");
          img.className = "thumb";
          img.loading = "lazy";
          const kind = entry.photos.includes("confirm") ? "confirm" : entry.photos[0];
          img.alt = (stageLabels[entry.photo_stage || kind] || "Ảnh lượt gắp") + " " + pointText(entry.center);
          img.src = "/api/train-tay/history/" + encodeURIComponent(entry.id) + "/image?kind=" + kind;
          img.title = "Bấm để xem ảnh lớn & đánh giá";
          img.onclick = () => openReviewDialog(entry);
          li.append(img);
        }
        const box = document.createElement("div");
        const head = document.createElement("div");
        head.className = "attempt-head";
        const state = document.createElement("b");
        state.textContent = names[entry.outcome] || entry.outcome;
        state.className = entry.outcome === "success" ? "ok" : entry.outcome === "failed" ? "miss" : "warn";
        const badge = document.createElement("span");
        const rInfo = entry.review && reviewLabels[entry.review.rating];
        badge.className = "badge" + (rInfo ? " " + rInfo[1] : "");
        badge.textContent = rInfo ? rInfo[0] : "Chưa đánh giá";
        const when = document.createElement("time");
        when.textContent = pointText(entry.center) + " · " + new Date(entry.at * 1000).toLocaleString("vi-VN");
        head.append(state, badge, when);

        const details = document.createElement("details"),
          summary = document.createElement("summary"),
          text = document.createElement("p");
        const adjText = formatDelta(entry.adjustment);
        summary.textContent =
          "Gắp " + entry.pose.join("° ") + "°" +
          (adjText ? " (chỉnh " + adjText + ")" : "") +
          (entry.photo_stage ? " · Ảnh " + (stageLabels[entry.photo_stage] || entry.photo_stage) :
            missingPreclose && entry.outcome !== "pending" ? " · Thiếu ảnh trước khi đóng kẹp" : "");
        const lines = [
          entry.message,
          ...(entry.alignment ? [alignmentText(entry.alignment)] : []),
          "Gắp: " + entry.pose.join("° ") + "°",
          "Nâng: " + entry.above_pose.join("° ") + "°",
        ];
        if (entry.base_pose && adjText)
          lines.push("Nội suy gốc: " + entry.base_pose.join("° ") + "° · Tinh chỉnh: " + adjText);
        if (entry.review) {
          const dText = formatDelta(entry.review.delta);
          lines.push(
            "Đánh giá người dùng: " + (rInfo ? rInfo[0] : entry.review.rating) +
            (dText ? " (gợi ý " + dText + ")" : entry.review.rating === "needs_tune" ? " (tự dò ±1–2° lần sau)" : "") +
            (entry.review.note ? " · " + entry.review.note : ""),
          );
        } else {
          lines.push(
            entry.feedback === 1 ? "Ghi nhận gắp thành công."
              : entry.feedback === -1 ? "Giảm ưu tiên cặp góc này tại đây."
              : "Không dùng để điều chỉnh góc.",
          );
        }
        text.textContent = lines.join("\n");
        details.append(summary, text);
        box.append(head, details);

        if (entry.outcome !== "pending") {
          const actions = document.createElement("div");
          actions.className = "review-actions";
          const curRating = entry.review?.rating || "";
          const makeBtn = (labelText, rating, cls) => {
            const btn = document.createElement("button");
            btn.type = "button";
            btn.textContent = labelText;
            if (curRating === rating) btn.className = cls;
            btn.onclick = () => submitQuickReview(entry, curRating === rating ? null : rating);
            return btn;
          };
          actions.append(
            makeBtn("✓ Đạt chuẩn", "good", "active-good"),
            makeBtn("↻ Chưa đủ tốt (±1–2°)", "needs_tune", "active-tune"),
            makeBtn("✕ Không đạt", "bad", "active-bad"),
          );
          const editBtn = document.createElement("button");
          editBtn.type = "button";
          editBtn.textContent = "Ảnh & chỉnh góc…";
          editBtn.onclick = () => openReviewDialog(entry);
          actions.append(editBtn);
          if (entry.outcome === "success" && curRating === "good") {
            const promoteBtn = document.createElement("button");
            promoteBtn.type = "button";
            promoteBtn.textContent = "↑ Cập nhật điểm chuẩn";
            promoteBtn.disabled = !!current?.mode;
            promoteBtn.onclick = () => promoteAttempt(entry);
            actions.append(promoteBtn);
          }
          box.append(actions);
        }
        li.append(box);
        list.append(li);
      }
    } catch {
      if (v === generation) $("counts").textContent = "Chưa đọc được lịch sử. Đang thử lại…";
    } finally {
      loadingHistory = false;
      if (v === generation && cursor === before) nextHistory = Date.now() + 1500;
    }
  }
  function alignmentText(a) {
    const pixel = p => "(" + p.map(n => n.toFixed(1)).join(", ") + ")";
    return "Tâm camera " + pixel(a.raw_px) + " → tâm đã căn " + pixel(a.corrected_px)
      + " · Sai số mốc " + a.error.toFixed(2) + " px";
  }
  function historyPage(cursor) {
    before = cursor;
    nextHistory = 0;
    loadHistory();
  }
  $("older").onclick = () => historyPage(journal?.next);
  $("latest").onclick = () => historyPage(null);
  function render() {
    const active = !!current?.mode,
      t = current?.training,
      candidate = t?.candidate;
    const cam = current?.cameras[camera.value];
    const reason = !current
      ? "Mất kết nối máy chủ."
      : !current.online
        ? "Mất kết nối ESP32."
        : !cam?.active
          ? "Camera chưa có ảnh."
          : current.testing
            ? "Đang chạy thử tay."
            : current.belt !== "STOPPED"
              ? "Dừng băng chuyền trước khi chạy tự động."
              : !config?.ready
                ? config?.message || "Đang kiểm tra cấu hình…"
                : !config.trainable
                  ? "Cấu hình hiện tại đang dùng tuyến khay khác."
                  : "";
    label("uart", current?.online ? "● ESP32 đã nối" : "● ESP32 ngoại tuyến", current?.online ? "ok" : "warn");
    label(
      "belt",
      current?.belt === "STOPPED"
        ? "Băng đã dừng"
        : current?.belt === "RUNNING"
          ? "Băng đang chạy"
          : "Chờ băng",
    );
    label(
      "notice",
      active ? current.message : reason || (observed?.prediction?.method === "affine"
        ? "Sẵn sàng. Máy sẽ tính góc gắp theo tâm từng kiện."
        : "Sẵn sàng. Máy sẽ gắp khi cảm biến phát hiện trụ và camera đọc được mã QR."),
      active || !reason ? "ok" : "warn",
    );
    $("toggle").disabled = busy || !current || (!active && !!reason);
    $("toggle").textContent = busy ? "Đang xử lý…" : active ? "Dừng tự động" : "Chạy tự động";
    $("toggle").classList.toggle("running", active);
    camera.disabled = busy || active;
    $("offline").hidden = !!cam?.active;
    if (!cam?.active && $("image").hasAttribute("src")) $("image").removeAttribute("src");
    if (cam?.active && !$("image").getAttribute("src")) $("image").src = "/api/cam/" + camera.value + "/stream";
    if (active) preview = null;
    $("outside").hidden = active || !observed?.auto_error;
    $("guide").textContent = active
      ? "Đang chạy tự động. Dừng máy để xem thử góc."
      : "Bấm vào ảnh để xem góc. Điểm xem thử không điều khiển tay.";
    $("reset").hidden = !preview;
    const point = preview?.center || candidate?.center || (active ? null : observed?.center_px);
    const prediction = preview
      ? preview.prediction
      : candidate?.prediction || (active ? null : observed?.prediction);
    $("alignment").textContent = candidate?.alignment
      ? alignmentText(candidate.alignment) : view?.message || "Đang kiểm tra mốc camera…";
    $("point").textContent = point ? pointText(point) + " px" : "Chờ tâm vật";
    $("title").textContent = preview ? "Xem thử góc" : candidate ? "Góc đang chạy" : "Góc dự kiến";
    const descriptions = {
      visual_corrected: "Đã chỉnh đế sau khi đo kẹp mở",
      human_approved: "Ưu tiên góc đã đánh giá Đạt chuẩn",
      rl_policy: "Hiệu chỉnh từ các mẫu đạt chuẩn gần đây",
      review_tuned: "Tự điều chỉnh ±1–2° từ đánh giá thực tế",
      miss_tuned: "Tự điều chỉnh ±1–2° sau lần gắp hụt",
      verified_history: "Ưu tiên cặp góc từng gắp thành công gần đây",
      affine: "Tự ước tính ngoài lưới từ các mẫu đã dạy · Gắp tại chỗ",
      segment: "Nội suy dọc đoạn nối",
      delaunay: "Nội suy trong tam giác",
      edge_taught: "Góc đã dạy tại mép băng",
      nearest_snap: "Dùng điểm đã thử gần nhất",
    };
    const adjLabel = prediction?.adjustment ? formatDelta(prediction.adjustment) : "";
    const methodText = prediction
      ? (descriptions[prediction.method] || prediction.method) + (adjLabel ? " (" + adjLabel + ")" : "")
      : preview?.error ||
          (!active && (observed?.auto_error || observed?.message)) ||
          "Chờ tâm vật trong vùng gắp.";
    label("method", methodText, prediction ? "ok" : "dim");
    $("angles").replaceChildren();
    for (const [title, pose] of [
      ["Gắp", prediction?.pose],
      ["Nâng", prediction?.above_pose],
    ]) {
      const row = $("angles").insertRow();
      row.insertCell().textContent = title;
      for (let i = 0; i < 6; i++) row.insertCell().textContent = pose?.[i] ?? "—";
    }
    for (const row of $("points").rows)
      row.classList.toggle("active", !!prediction?.samples?.includes(row.dataset.key));
    for (const li of $("checks").children) li.classList.toggle("ok", !!candidate?.[li.dataset.key]);
    $("phase").textContent = active
      ? current.pick_state === "awaiting_review"
        ? "Chờ đánh giá"
        : candidate
          ? "Đang kiểm tra"
          : "Đang chạy"
      : "Đã tắt tự động";
    const pr = current?.pick_state === "awaiting_review" ? current.pending_review : null;
    $("reviewBar").hidden = !pr;
    if (pr) {
      $("reviewBarText").textContent =
        `Đã gắp (${pr.zone}) tại ${pointText(pr.center)} · Gắp ${pr.pose.join("° ")}°. Đánh giá để chạy tiếp.`;
    }
    label(
      "decision",
      candidate?.reason ||
        (candidate
          ? "Đang chờ đủ xác nhận. Mẫu chưa được lưu."
          : "Ghi mọi lượt vào lịch sử. Chỉ thêm mẫu chuẩn sau khi xác nhận thành công."),
      candidate?.reason ? "warn" : "dim",
    );
    $("session").textContent = (t?.learned || 0) + " điểm mới trong phiên";
    align();
    draw(point, prediction);
  }
  function changeCamera() {
    generation++;
    clickId++;
    nextCheck = nextMap = 0;
    config = preview = observed = view = library = null;
    journal = before = null;
    historyKey = "";
    nextHistory = 0;
    $("older").hidden = $("latest").hidden = true;
    $("history").replaceChildren();
    $("counts").textContent = "Đang đọc lịch sử…";
    $("reviewCounts").textContent = "";
    $("reportStatus").textContent = "";
    $("image").removeAttribute("src");
    $("feedback").textContent = "";
    showMap({ points: [] });
    render();
  }
  camera.onchange = changeCamera;
  $("image").onerror = () => {
    $("image").removeAttribute("src");
    $("offline").hidden = false;
  };
  $("reset").onclick = () => {
    clickId++;
    preview = null;
    render();
  };
  canvas.onclick = async (e) => {
    if (busy || current?.mode || !view?.matrix || !library?.auto) return;
    const rect = canvas.getBoundingClientRect(),
      id = ++clickId;
    const center = [
      Math.floor(((e.clientX - rect.left) * 640) / rect.width),
      Math.floor(((e.clientY - rect.top) * 480) / rect.height),
    ];
    try {
      const prediction = await api(
        "train-tay/preview?slot=" + camera.value + "&x=" + center[0] + "&y=" + center[1],
      );
      if (id === clickId) preview = { center, prediction };
    } catch (e) {
      if (id === clickId) preview = { center, error: e.message };
    }
    render();
  };
  async function inspect() {
    if (updating || !current?.cameras[camera.value]?.active) return;
    updating = true;
    const v = generation,
      q = "?slot=" + camera.value;
    try {
      if (Date.now() >= nextMap) {
        const data = await api("teach/map" + q);
        if (v !== generation) return;
        showMap(data);
        nextMap = Date.now() + 4000;
      }
      if (!current?.mode && Date.now() >= nextCheck) {
        const [check, ready] = await Promise.all([api("teach/check" + q), api("line/readiness" + q)]);
        if (v !== generation || current?.mode) return;
        view = check.view;
        observed = check.object;
        config = ready;
        if (view.state !== "ok") {
          preview = null;
          observed = { message: view.message };
        }
        nextCheck = Date.now() + 1000;
      }
    } catch (e) {
      if (v === generation) {
        config = { ready: false, message: e.message };
        observed = view = preview = null;
        nextCheck = Date.now() + 1000;
      }
    } finally {
      updating = false;
      render();
    }
  }
  async function poll() {
    try {
      const data = await api("line/status");
      if (data.mode !== current?.mode) {
        config = null;
        nextCheck = nextMap = 0;
        clickId++;
      }
      current = data;
      if (data.mode && camera.value !== String(data.slot)) {
        camera.value = String(data.slot);
        changeCamera();
      }
    } catch {
      current = config = view = observed = preview = null;
    }
    render();
    if (!document.hidden) {
      inspect();
      loadHistory();
    }
    setTimeout(poll, document.hidden ? 1600 : 350);
  }
  async function command(path) {
    busy = true;
    $("feedback").textContent = "";
    render();
    try {
      await api(path, "POST");
      if (path === "system/estop") $("feedback").textContent = "Đã gửi lệnh dừng khẩn cấp.";
    } catch (e) {
      $("feedback").textContent = e.message;
    } finally {
      busy = false;
      config = null;
      nextCheck = 0;
      render();
    }
  }
  function describeNextPrediction(pred) {
    if (!pred) return "";
    const adj = formatDelta(pred.adjustment);
    return (
      "Lần sau tại điểm này: Gắp " +
      pred.pose.join("° ") +
      "°" +
      (adj ? " (" + adj + ")" : "")
    );
  }
  async function submitQuickReview(entry, rating) {
    $("feedback").textContent = "";
    try {
      const res = await api(
        "train-tay/history/" + encodeURIComponent(entry.id) + "/review",
        "POST",
        { rating, delta: null, note: entry.review?.note || "" },
      );
      const nextText = describeNextPrediction(res.next_prediction);
      $("reportStatus").textContent =
        (rating === "good"
          ? "Đã đánh giá Đạt chuẩn. "
          : rating === "needs_tune"
            ? "Đã đánh dấu Chưa đủ tốt — lần sau sẽ tự chỉnh ±1–2°. "
            : rating === "bad"
              ? "Đã đánh dấu Không đạt — sẽ tránh cặp góc này. "
              : "Đã xóa đánh giá. ") + nextText;
      nextHistory = nextCheck = nextMap = 0;
      loadHistory();
    } catch (e) {
      $("feedback").textContent = e.message;
    }
  }
  function syncDialogButtons() {
    for (const btn of $("dlgRatings").querySelectorAll("button")) {
      const r = btn.dataset.rating;
      btn.className = "btn-sm" + (
        r === dialogRating && r === "good" ? " active-good"
          : r === dialogRating && r === "needs_tune" ? " active-tune"
          : r === dialogRating && r === "bad" ? " active-bad" : ""
      );
    }
    $("dlgDeltaBox").hidden = dialogRating !== "needs_tune" && dialogRating !== "bad";
  }
  function openReviewDialog(entry) {
    dialogEntry = entry;
    dialogRating = entry.review?.rating || (entry.outcome === "success" ? "good" : "needs_tune");
    $("dlgTitle").textContent = "Đánh giá lượt gắp · " + pointText(entry.center);
    const photoWrap = $("dlgPhotoWrap");
    const tabs = $("dlgPhotoTabs");
    tabs.replaceChildren();
    const kinds = entry.photos || [];
    const kindNames = { confirm: entry.photo_stage === "preclose" ? "Trước khi đóng kẹp" : "Ảnh xác nhận cũ",
                        before: "Trước khi hạ tay", after: "Sau gắp" };
    if (kinds.length) {
      photoWrap.hidden = false;
      const setKind = (k) => {
        $("dlgPhoto").src =
          "/api/train-tay/history/" + encodeURIComponent(entry.id) + "/image?kind=" + encodeURIComponent(k);
        for (const b of tabs.querySelectorAll("button"))
          b.className = "btn-sm" + (b.dataset.kind === k ? " active-good" : "");
      };
      for (const k of kinds) {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "btn-sm";
        b.dataset.kind = k;
        b.textContent = kindNames[k] || k;
        b.onclick = () => setKind(k);
        tabs.append(b);
      }
      setKind(kinds.includes("confirm") ? "confirm" : kinds[0]);
    } else {
      photoWrap.hidden = true;
      $("dlgPhoto").removeAttribute("src");
    }
    if (entry.photo_stage === "preclose") {
      api("train-tay/history/" + encodeURIComponent(entry.id) + "/alignment")
        .then((result) => {
          if (dialogEntry === entry)
            $("dlgMeta").textContent = "Trước khi đóng kẹp · " + result.message + "\n" + $("dlgMeta").textContent;
        })
        .catch(() => {}); // The measurement is optional.
    }
    const adj = formatDelta(entry.adjustment);
    $("dlgMeta").textContent = [
      ...(entry.visual_checks || []).map((v) => v.reason),
      ...(entry.capture_mode === "preclose" && !kinds.includes("confirm")
        ? ["Thiếu ảnh trước khi đóng kẹp. Chỉ có ảnh tham khảo ở thời điểm khác."] : []),
      "Thời gian: " + new Date(entry.at * 1000).toLocaleString("vi-VN") + " · Trạng thái: " + entry.outcome,
      "Gắp: " + entry.pose.join("° ") + "° | Nâng: " + entry.above_pose.join("° ") + "°",
      ...(entry.base_pose && adj ? ["Nội suy gốc: " + entry.base_pose.join("° ") + "° · Đã chỉnh: " + adj] : []),
      entry.message,
    ].join("\n");
    const d = entry.review?.delta || [0, 0, 0, 0];
    for (let i = 0; i < 4; i++) $("d" + i).value = String(d[i] || 0);
    $("reviewNote").value = entry.review?.note || "";
    $("dlgPreview").textContent = "";
    syncDialogButtons();
    $("reviewDialog").showModal();
  }
  for (const btn of $("dlgRatings").querySelectorAll("button")) {
    btn.onclick = () => {
      dialogRating = btn.dataset.rating;
      syncDialogButtons();
    };
  }
  $("dlgClose").onclick = () => $("reviewDialog").close();
  $("dlgSave").onclick = async () => {
    if (!dialogEntry) return;
    const rating = dialogRating || null;
    const delta =
      rating === "needs_tune" || rating === "bad"
        ? [0, 1, 2, 3].map((i) => Number($("d" + i).value) || 0)
        : null;
    const note = $("reviewNote").value.trim();
    $("dlgSave").disabled = true;
    try {
      const res = await api(
        "train-tay/history/" + encodeURIComponent(dialogEntry.id) + "/review",
        "POST",
        { rating, delta: delta && delta.some(Boolean) ? delta : null, note },
      );
      const nextText = describeNextPrediction(res.next_prediction);
      $("dlgPreview").textContent = nextText || "Đã lưu đánh giá.";
      $("reportStatus").textContent = "Đã cập nhật đánh giá. " + nextText;
      nextHistory = nextCheck = nextMap = 0;
      loadHistory();
      $("reviewDialog").close();
    } catch (e) {
      $("dlgPreview").textContent = e.message;
    } finally {
      $("dlgSave").disabled = false;
    }
  };
  async function promoteAttempt(entry) {
    if (!confirm("Cập nhật cặp góc Đạt chuẩn này vào lưới điểm chuẩn (samples)?")) return;
    $("feedback").textContent = "";
    try {
      const res = await api("train-tay/history/" + encodeURIComponent(entry.id) + "/promote", "POST");
      $("reportStatus").textContent =
        (res.action === "updated" ? "Đã cập nhật điểm chuẩn " : "Đã thêm điểm chuẩn mới ") +
        pointText(res.center_px) + " từ lượt gắp Đạt chuẩn.";
      nextMap = nextCheck = nextHistory = 0;
      inspect();
      loadHistory();
    } catch (e) {
      $("feedback").textContent = e.message;
    }
  }
  $("exportReport").onclick = async () => {
    $("feedback").textContent = "";
    $("exportReport").disabled = true;
    try {
      const res = await api("train-tay/report-profile/save?slot=" + camera.value, "POST");
      const s = res.profile.summary;
      const warn = s.warnings?.length ? " · Lưu ý: " + s.warnings.join(" ") : "";
      $("reportStatus").textContent =
        `Đã lưu gói chuẩn báo cáo (${s.approved_points}/${s.total_points} điểm đạt chuẩn, ${s.reviews.good || 0} lượt duyệt)${warn}`;
      const blob = new Blob([JSON.stringify(res.profile, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "report_profile.json";
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) {
      $("feedback").textContent = e.message;
    } finally {
      $("exportReport").disabled = false;
    }
  };
  async function continueFromBar(rating) {
    $("feedback").textContent = "";
    $("barGood").disabled = $("barTune").disabled = true;
    try {
      await api("line/review-continue", "POST", { attempt_id: current.pending_review.attempt_id, rating, delta: null, note: "" });
      nextHistory = nextCheck = nextMap = 0;
      loadHistory();
    } catch (e) {
      $("feedback").textContent = e.message;
    } finally {
      $("barGood").disabled = $("barTune").disabled = false;
    }
  }
  $("barGood").onclick = () => continueFromBar("good");
  $("barTune").onclick = () => continueFromBar("needs_tune");
  $("stop").onclick = () => command("system/estop");
  $("toggle").onclick = () => {
    if (busy || !current) return;
    if (current.mode) return command("line/stop");
    if (
      confirm(
        "Chạy gắp tự động liên tục với vật thật? Đảm bảo đường tay quay và điểm thả thông thoáng. Điểm xem thử không được dùng để điều khiển.",
      )
    )
      command("line/start?mode=train&slot=" + camera.value);
  };
  poll();
}
