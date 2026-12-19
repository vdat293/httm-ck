import { createPoseEditor } from "./arm.js";

export function setupTeach() {
  const $ = (id) => document.getElementById(id);
  const joints = ["Đế", "Vai", "Khuỷu", "Cổ tay", "Xoay kẹp", "Kẹp"];
  let map = { points: [], triangles: [] },
    frame = null,
    point = null,
    prediction = null;
  let serial = {},
    busy = false,
    ready = false,
    version = 0,
    requestId = 0;
  const scope = () => new URLSearchParams({ slot: $("slot").value, group: $("group").value.trim() });
  const api = async (url, method = "GET", data, signal) => {
    const response = await fetch(url, {
      method,
      signal,
      cache: "no-store",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    });
    const result = await response.json();
    if (!response.ok || result.ok === false)
      throw Error(
        typeof result.detail === "string" ? result.detail : result.message || "Thao tác không thành công.",
      );
    return result;
  };
  function note(message, error = false) {
    $("message").textContent = message;
    $("message").classList.toggle("warn", error);
  }
  function xyzText(v) {
    return v
      ? "Đầu kẹp  ·  " + ["x", "y", "z"].map((k) => k.toUpperCase() + " " + v[k].toFixed(1)).join("   ") + " mm"
      : "XYZ (mm) chưa có dữ liệu hiệu chuẩn.";
  }
  let streak = [],
    observed = null,
    checking = false,
    viewBlocked = true;
  let trial = null, edge = null;
  function selectEdge(side) {
    if (trial || busy) return;
    edge = side;
    streak = [];
    buttons();
    draw();
  }
  $("topEdge").onclick = () => selectEdge("top");
  $("bottomEdge").onclick = () => selectEdge("bottom");
  $("freeEdge").onclick = () => selectEdge(null);
  function edgeRadius() {
    return map.edge_radii?.[edge] ?? map.edge_radius;
  }
  function edgeGuide() {
    for (const [mode, id, label] of [["top","topEdge","Dạy mép trên"], ["bottom","bottomEdge","Dạy mép dưới"], [null,"freeEdge","Tự chọn"]]) {
      const el = $(id);
      el.disabled = busy || !!trial || (!!mode && !map.edge_guides);
      el.setAttribute("aria-pressed", String(mode === edge));
      el.textContent = label + (mode && map.points.some(p => p.trial?.edge === mode) ? " ✓" : "");
    }
    const guide = $("edgeGuide"), goal = map.edge_guides?.[edge];
    guide.hidden = !goal || !!trial;
    if (guide.hidden) return true;
    const offset = observed && goal.map((x,i) => Math.round(x-observed[i]));
    const inside = offset && Math.hypot(...offset) <= edgeRadius();
    const directions = offset && [offset[0] ? (offset[0]>0?"phải ":"trái ")+Math.abs(offset[0])+" px" : "",
                                   offset[1] ? (offset[1]>0?"xuống ":"lên ")+Math.abs(offset[1])+" px" : ""].filter(Boolean).join(", ");
    guide.textContent = "Đích (" + goal.join(", ") + ") · " +
      (!ready ? "Dừng chế độ tự động và băng chuyền trước khi dạy." : !observed ? "Đặt trụ vào vòng xanh, để lộ thân và đáy." :
        !inside ? "Dịch trụ trên ảnh " + directions + "." :
        streak.length < 3 ? "Giữ trụ đứng yên · " + streak.length + "/3 ảnh." : "Tâm ổn định. Bấm Ghi tâm trụ.") +
        (edge === "top" ? " Khi chạy tự động, camera cần đọc được mã QR." : "");
    return inside && streak.length === 3;
  }
  const trialIntro = $("trialHelp").textContent;
  let liveMatrix = null;
  function alignStream() {
    const el = $("image");
    el.style.transformOrigin = "0 0";
    if (frame || !liveMatrix || !map.frame_size || !el.clientWidth || !el.clientHeight) {
      el.style.transform = "none";
      return;
    }
    // Conjugate the pixel homography by the screen scale. Frozen images are already rectified.
    const sx = el.clientWidth / map.frame_size[0],
      sy = el.clientHeight / map.frame_size[1];
    const [[a, b, c], [d, e, f], [g, h, k]] = liveMatrix;
    el.style.transform =
      "matrix3d(" +
      [a, (d * sy) / sx, 0, g / sx, (b * sx) / sy, e, 0, h / sy, 0, 0, 1, 0, c * sx, f * sy, 0, k].join(",") +
      ")";
  }
  window.addEventListener("resize", alignStream);
  function guide(ctx) {
    if (!$("guide").checked || frame || ctx.canvas.width !== 640 || ctx.canvas.height !== 480) return;
    ctx.save();
    ctx.lineWidth = 2;
    ctx.setLineDash([5, 3]);
    ctx.strokeStyle = "#ffb34d";
    for (const [x, y] of [
      [80, 60],
      [36, 391],
      [241, 384],
      [507, 389],
      [591, 50],
    ])
      ctx.strokeRect(x - 23, y - 23, 46, 46);
    ctx.strokeStyle = "#57ffcf";
    ctx.fillStyle = "#092837dd";
    ctx.font = "bold 19px system-ui";
    ctx.textAlign = "center";
    [
      [163, 35],
      [463, 35],
      [420, 422],
      [129, 422],
    ].forEach(([x, y], i) => {
      ctx.fillStyle = "#092837dd";
      ctx.fillRect(x - 24, y - 24, 48, 48);
      ctx.strokeRect(x - 24, y - 24, 48, 48);
      ctx.fillStyle = "#77ffdc";
      ctx.fillText(i, x, y + 6);
    });
    ctx.restore();
  }
  $("guide").onchange = draw;
  async function reportTags(view, query, v) {
    const el = $("tagState");
    $("newRef").hidden = view.state !== "unset" || map.points.length > 0 || !!frame;
    if (!view.ids) {
      el.textContent = "";
      return;
    }
    el.textContent =
      "ArUco · " +
      view.ids.length +
      "/4 mã" +
      (view.ids.length ? " (" + view.ids.join(", ") + ")" : "") +
      (view.registered ? " · Đã lưu mốc" : " · Chưa ghép mốc");
    if (!view.candidate || !ready || frame || document.hidden) return;
    el.textContent = "Đã thấy 4 mã · Đang xác minh qua 3 ảnh…";
    try {
      await api("/api/teach/register-markers?" + query, "POST");
      if (v === version) el.textContent = "Đã ghép 4 mã với khung gốc.";
    } catch (e) {
      if (v === version) el.textContent = e.message;
    }
  }

  function blockView(message) {
    liveMatrix = null;
    alignStream();
    streak = [];
    observed = null;
    viewBlocked = true;
    $("newRef").hidden = true;
    $("viewState").textContent = message;
    $("viewState").className = "warn";
    $("objectState").textContent = "";
    if (prediction) {
      ++requestId;
      prediction = null;
      angles();
      $("predictNote").textContent = "Kiểm tra lại khung trước khi tính góc.";
    }
    draw();
    buttons();
  }
  async function checkView() {
    if (checking || document.hidden) return;
    const v = version,
      query = scope().toString();
    checking = true;
    try {
      const trialQuery = trial ? "&trial_id=" + encodeURIComponent(trial.id) : "";
      const result = await api("/api/teach/check?" + query + trialQuery, "GET", undefined, AbortSignal.timeout(3500));
      if (v !== version || query !== scope().toString()) return;
      const { view, object: o, timestamp } = result;
      if (view.state === "blocked") await reportTags(view, query, v);
      if (view.state === "blocked" || (map.camera_uid && result.camera_uid !== map.camera_uid)) {
        blockView(view.state === "blocked" ? view.message : "Camera đã đổi. Chọn lại camera.");
        return;
      }
      liveMatrix = view.matrix || null;
      alignStream();
      viewBlocked = false;
      $("viewState").textContent = "Trực tiếp · " + view.message;
      $("viewState").className = view.state === "ok" ? "ok" : "dim";
      observed = o?.center_px || null;
      let message = o?.message || "";
      if (observed && (edge || o?.auto_method || o?.close) && ready) {
        const last = streak.at(-1);
        if (
          last &&
          (last.sample !== o.sample ||
            timestamp <= last.time ||
            timestamp - last.time > 2.5 ||
            Math.hypot(...observed.map((n, i) => n - last.center[i])) > 3)
        )
          streak = [];
        streak.push({ sample: o.sample, time: timestamp, center: observed });
        streak = streak.slice(-3);
      } else streak = [];
      if (observed) {
        const index = map.points.findIndex((p) => p.id === o.sample);
        const label = index < 0 ? "mẫu gần nhất" : "mẫu #" + (index + 1);
        message =
          "Tâm (" + observed.map(Math.round).join(", ") + ") · cách " + label + " " + o.offset + " px. ";
        if (o.untrained) message = "Tâm (" + observed.map(Math.round).join(", ") + ") · Chưa có mẫu gắp. ";
        if (!ready) message += "Chờ ESP32 và băng dừng.";
        else if (o.untrained) message += edge ? "Xem hướng dẫn đặt trụ ở mép đã chọn." : "Có thể ghi tâm đầu tiên.";
        else if (o.auto_error) message = o.auto_error;
        else if (o.auto_method === "verified_history") message += "Máy ưu tiên góc đã gắp thành công gần tâm này.";
        else if (o.auto_method === "edge_taught") message += "Dùng cặp góc đã dạy tại mép này.";
        else if (o.auto_method === "affine") message += "Máy ước tính góc gắp tại chỗ từ các mẫu đã dạy.";
        else if (o.auto_method === "nearest_snap") message += "Máy dùng góc đã thử tại " + label + ".";
        else if (o.auto_method) message += "Trong vùng gắp tự động · " + (streak.length === 3 ? "Tâm ổn định." : "Đang kiểm tra…");
        else if (o.close)
          message += streak.length === 3 ? "Khớp vị trí qua 3 ảnh." : "Đang kiểm tra " + streak.length + "/3.";
        else
          message +=
            "Đến mốc: " +
            [
              o.dx ? (o.dx > 0 ? "phải " : "trái ") + Math.abs(o.dx) + " px" : "",
              o.dy ? (o.dy > 0 ? "xuống " : "lên ") + Math.abs(o.dy) + " px" : "",
            ]
              .filter(Boolean)
              .join(", ") +
            ".";
      }
      $("objectState").textContent = message;
      $("objectState").className = streak.length === 3 ? "ok" : "dim";
      draw();
      buttons();
      await reportTags(view, query, v);
    } catch (e) {
      if (v === version) blockView("Chưa xác minh khung · " + e.message);
    } finally {
      checking = false;
    }
  }
  $("newRef").onclick = () =>
    run(async () => {
      await api("/api/teach/reference?" + scope(), "POST");
      $("newRef").hidden = true;
      await checkView();
      note("Đã lưu khung chuẩn cho bộ mẫu mới.");
    });
  $("recheck").onclick = () => {
    streak = [];
    checkView();
  };
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) blockView("Tạm ngừng kiểm tra.");
    else checkView();
  });

  const poseEditor = createPoseEditor(run, data => {
    serial.servo_angles = data.pose;
    serial.servo_pose_reported = true;
    angles();
  });
  function buttons() {
    poseEditor.update(serial, ready && !frame, busy, !!frame);
    $("newRef").disabled = busy || !ready || !!frame;
    $("trialPanel").hidden = $("group").value.trim() !== "Mặc định" || !!frame;
    const verified = edgeGuide();
    $("trial").disabled = busy || !ready || viewBlocked || (!trial && !verified);
    $("cancelTrial").hidden = !trial;
    $("retakeOpen").hidden = !trial?.open || !!trial.grip;
    $("retakeOpen").disabled = $("trial").disabled;
    $("trial").textContent = !trial ? "Ghi tâm trụ để gắp tự động" : trial.grip ? "Ghi góc nâng và lưu" : trial.open ? "Ghi góc gắp" : "Ghi kẹp mở";
    $("trialHelp").textContent = !trial ? trialIntro : "Tâm (" + trial.center_px.join(", ") + "). " +
      (trial.grip ? "Nâng thẳng vật lên, giữ S0, S4 và S5. Chỉ lưu khi đã nâng thành công."
                  : trial.open ? "Giữ nguyên S0–S4, đóng S5 tới 96° rồi ghi góc gắp."
                  : "Hạ tay tới điểm gắp. Giữ S4 = 90°, S5 = 63° rồi ghi kẹp mở trước khi đóng.");
    $("capture").disabled = busy || !ready || viewBlocked || !!trial;
    $("preview").disabled = busy || viewBlocked || !!trial;
    $("back").disabled = busy || !frame;
    $("controls").hidden = !frame;
    $("save").hidden = !frame?.pose;
    $("save").disabled = viewBlocked || busy || !point || !frame?.pose;
    for (const e of [$("group"), $("slot"), $("x"), $("y")]) e.disabled = busy;
    if (trial) $("slot").disabled = $("group").disabled = true;
    for (const b of $("moves").querySelectorAll("button")) b.disabled = busy || !ready || !!frame;
  }
  async function run(fn) {
    if (busy) return;
    busy = true;
    buttons();
    try {
      await fn();
    } catch (e) {
      note(e.message, true);
    } finally {
      busy = false;
      buttons();
    }
  }
  function angles() {
    const presets = [];
    if (prediction) {
      presets.push({name:"Góc nội suy", pose:prediction.pose}, {name:"Góc nâng nội suy", pose:prediction.above_pose});
    }
    map.points.forEach((p, index) => {
      const label = "#" + (index + 1) + " · (" + p.center_px.join(", ") + ")";
      presets.push({name:label + (p.trial ? " · Gắp" : ""), pose:p.pose},
                   {name:label + " · Nâng", pose:p.trial?.lift_pose});
    });
    poseEditor.presets(presets);
    const pose = frame?.pose || (serial.servo_pose_reported ? serial.servo_angles : null);
    $("joints").innerHTML =
      "<small>Khớp</small><small>" +
      (frame?.pose ? "Khi chụp" : "Hiện tại") +
      "</small><small>Nội suy</small>" +
      joints
        .map(
          (name, i) =>
            "<span><em>S" +
            i +
            "</em>" +
            name +
            '</span><b class="' +
            (frame?.outputs?.[i] === "0" ? "warn" : "") +
            '">' +
            (pose ? pose[i] + "°" : "—") +
            "</b><strong>" +
            (prediction ? prediction.pose[i] + "°" : "—") +
            "</strong>",
        )
        .join("");
    $("stamp").textContent = frame ? new Date(frame.captured_at * 1000).toLocaleTimeString("vi-VN") : "ESP32";
    $("xyz").textContent = prediction
      ? "Nội suy · " + xyzText(prediction.xyz)
      : frame?.pose
        ? xyzText(frame.xyz)
        : "";
    const warnings = [];
    if (frame?.pose && !frame.outputs) warnings.push("Chưa xác minh được xung servo.");
    if (frame?.outputs?.includes("0"))
      warnings.push(
        "Chưa có xung ở " +
          joints.flatMap((_, i) => (frame.outputs[i] === "0" ? ["S" + i] : [])).join(", ") +
          ". Góc có thể là giá trị tạm.",
      );
    if (prediction?.uncertain.length)
      warnings.push("Mẫu chưa xác nhận xung ở " + prediction.uncertain.map((i) => "S" + i).join(", ") + ".");
    $("issue").textContent = warnings.join(" ");
    for (const [i, row] of [...$("rows").children].entries())
      row.classList.toggle("used", !!prediction?.samples.includes(map.points[i]?.id));
  }
  async function status() {
    try {
      const d = await api("/api/status");
      serial = d.serial;
      ready =
        serial.connected &&
        serial.uart_live &&
        serial.belt_state === "STOPPED" &&
        !d.pick_auto.active &&
        !d.pick_test.running;
      $("serial").textContent =
        !serial.connected || !serial.uart_live
          ? "Mất kết nối ESP32"
          : ready
            ? "ESP32 · Băng đã dừng"
            : "Chờ dừng hệ thống";
      $("serial").classList.toggle("warn", !ready);
      $("serial").classList.toggle("ok", ready);
    } catch {
      ready = false;
      serial = {};
      $("serial").textContent = "Mất kết nối máy chủ";
      $("serial").className = "tag warn";
    }
    buttons();
    if (!frame?.pose) angles();
  }
  function target(ctx, [x, y]) {
    ctx.save();
    ctx.translate(x, y);
    ctx.lineWidth = 2.5;
    ctx.strokeStyle = "#ffcf5c";
    ctx.shadowColor = "#000";
    ctx.shadowBlur = 3;
    ctx.beginPath();
    ctx.arc(0, 0, 11, 0, 2 * Math.PI);
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(-19, 0);
    ctx.lineTo(19, 0);
    ctx.moveTo(0, -19);
    ctx.lineTo(0, 19);
    ctx.stroke();
    ctx.restore();
  }
  function draw() {
    const canvas = $("overlay"),
      ctx = canvas.getContext("2d");
    const [w, h] = frame?.frame_size || map.frame_size || [640, 480];
    canvas.width = w;
    canvas.height = h;
    $("stage").style.aspectRatio = w + "/" + h;
    alignStream();
    guide(ctx);
    if (viewBlocked && !frame) return;
    if (map.auto?.row.length) {
      ctx.beginPath();
      ctx.lineCap = "round";
      ctx.moveTo(...map.auto.row[0]);
      map.auto.row.slice(1).forEach((p) => ctx.lineTo(...p));
      ctx.strokeStyle = "#53e1c06b";
      ctx.lineWidth = 16;
      ctx.stroke();
      ctx.lineWidth = 1;
    }
    for (const tri of map.auto?.triangles ?? map.triangles) {
      ctx.beginPath();
      tri.forEach((index, i) => {
        const p = map.auto ? map.auto.vertices[index] : map.points[index].center_px;
        if (i) ctx.lineTo(...p);
        else ctx.moveTo(...p);
      });
      ctx.closePath();
      ctx.strokeStyle = "#36e7bf";
      ctx.lineWidth = 1.7;
      ctx.stroke();
      ctx.fillStyle = "#10cea735";
      ctx.fill();
    }
    map.points.forEach((p, i) => {
      const [x, y] = p.center_px;
      // Separate labels for nearby trials while keeping the measured vertices exact.
      const neighbor = map.points.find(q => q !== p && Math.hypot(x-q.center_px[0], y-q.center_px[1]) < 22);
      let lx = x, ly = y;
      if (neighbor) {
        const angle = Math.atan2(y-neighbor.center_px[1], x-neighbor.center_px[0]);
        lx = Math.max(11, Math.min(w-11, x + 23*Math.cos(angle)));
        ly = Math.max(11, Math.min(h-11, y + 23*Math.sin(angle)));
        ctx.beginPath();
        ctx.moveTo(x, y);
        ctx.lineTo(lx, ly);
        ctx.strokeStyle = "#87d7ff";
        ctx.stroke();
        ctx.beginPath();
        ctx.arc(x, y, 3, 0, Math.PI*2);
        ctx.fillStyle = "#87d7ff";
        ctx.fill();
      }
      ctx.beginPath();
      ctx.arc(lx, ly, 10, 0, Math.PI * 2);
      ctx.fillStyle = prediction?.samples.includes(p.id) ? "#42f1c0" : "#87d7ff";
      ctx.fill();
      ctx.strokeStyle = "#0c2034";
      ctx.stroke();
      ctx.fillStyle = "#0a1725";
      ctx.font = "bold 12px system-ui";
      ctx.textAlign = "center";
      ctx.fillText(i + 1, lx, ly + 4);
    });
    if (edge && map.edge_guides && !frame && !trial && $("group").value.trim() === "Mặc định") {
      const [x,y] = map.edge_guides[edge];
      ctx.save();
      ctx.strokeStyle = "#4effc0";
      ctx.fillStyle = "#26dea835";
      ctx.lineWidth = 3;
      ctx.beginPath();
      ctx.arc(x,y,edgeRadius(),0,Math.PI*2);
      ctx.fill(); ctx.stroke();
      ctx.fillStyle = "#07201f";
      ctx.fillRect(x+20,y-12,105,24);
      ctx.fillStyle = "#70ffda";
      ctx.font = "bold 14px system-ui";
      ctx.fillText(edge === "top" ? "MÉP TRÊN" : "MÉP DƯỚI",x+28,y+5);
      ctx.restore();
    }
    if (trial) target(ctx, trial.center_px);
    else if (point) target(ctx, point);
    else if (!frame && observed) target(ctx, observed);
    $("coord").textContent = point ? "X " + point[0] + "   Y " + point[1] + " px" : "X —   Y — px";
  }
  function library() {
    $("count").textContent = map.points.length + " mẫu";
    $("trialNote").hidden = !map.points.some((p) => p.trial);
    $("coverage").textContent = map.auto?.triangles.length
      ? "Tự động · " + map.auto.vertices.length + " mẫu gắp và nâng · " + map.auto.triangles.length +
        " tam giác. Nội suy X và Y trong vùng xanh. Ngoài vùng, chỉ dùng mẫu đã gắp cách tâm tối đa 8 px."
      : map.auto?.row.length
      ? "Máy đang nội suy dọc dải xanh (±8 px). Ghi tâm trụ để thêm mẫu lệch sang bên. Dạy các góc và giữa vùng cần gắp."
      : map.triangles.length
        ? map.triangles.length + " tam giác xem trước. Chưa có vùng gắp tự động."
        : map.points.length < 3
          ? "Cần thêm " + (3 - map.points.length) + " điểm để tạo tam giác nội suy."
          : "Các điểm quá gần hoặc thẳng hàng. Thêm điểm cách xa đường nối các mẫu.";
    $("source").textContent = map.frame_size ? map.frame_size.join(" × ") + " px · " + map.camera_uid : "";
    $("empty").hidden = !!map.points.length;
    $("table").hidden = !map.points.length;
    $("groups").replaceChildren(...(map.groups || []).map((g) => new Option(g, g)));
    $("rows").replaceChildren();
    map.points.forEach((p, i) => {
      const row = $("rows").insertRow(),
        pic = document.createElement("img"),
        open = document.createElement("button");
      pic.src = "/api/teach/" + p.id + "/image";
      pic.alt = "Xem ảnh " + (i + 1);
      pic.loading = "lazy";
      open.append(pic);
      open.style.padding = "2px";
      row.insertCell().append(open);
      open.onclick = async () => {
        try {
          await pic.decode();
          const c = $("large");
          [c.width, c.height] = p.frame_size;
          const ctx = c.getContext("2d");
          ctx.drawImage(pic, 0, 0);
          target(ctx, p.center_px);
          $("caption").textContent =
            "Mẫu " + (i + 1) + " · " + p.center_px.join(", ") + " px · " + p.pose.join("°, ") + "°";
          $("photoXYZ").textContent = p.trial
            ? (p.trial.photo_stage === "before" ? "Ảnh trước khi gắp" : "Ảnh lúc nâng") + " · Mở S5 " +
              p.trial.open_angle +
              "° · Góc nâng " +
              p.trial.lift_pose.join("°, ") +
              "°. Dấu cộng là tâm trước khi gắp."
            : xyzText(p.xyz);
          $("photo").showModal();
        } catch {
          note("Không đọc được ảnh đã lưu.", true);
        }
      };
      row.insertCell().textContent = "#" + (i + 1) + (p.trial?.source === "auto" ? " · Tự học" : p.trial ? " · Đã gắp" : "");
      row.insertCell().textContent = p.center_px.join(", ");
      p.pose.forEach((value, j) => {
        const cell = row.insertCell();
        cell.textContent = value + "°";
        if (p.outputs?.[j] !== "1") {
          cell.className = "warn";
          cell.textContent += " *";
          cell.title = "Chưa xác nhận xung servo";
        }
      });
      row.insertCell().textContent = new Date(p.captured_at * 1000).toLocaleString("vi-VN");
      const del = document.createElement("button");
      del.textContent = "Xóa";
      row.insertCell().append(del);
      del.onclick = () =>
        run(async () => {
          if (!confirm("Xóa ảnh và điểm mẫu #" + (i + 1) + "?")) return;
          await api("/api/teach/" + p.id, "DELETE");
          await refresh();
          await select(point);
        });
    });
  }
  async function refresh() {
    const v = ++version,
      result = await api("/api/teach/map?" + scope());
    if (v !== version) return;
    if (
      frame &&
      (frame.camera_uid !== result.camera_uid ||
        frame.frame_size.join() !== result.frame_size.join() ||
        frame.group !== $("group").value.trim())
    ) {
      live();
      throw Error("Camera hoặc bộ mẫu đã đổi. Chụp lại.");
    }
    map = result;
    library();
    angles();
    draw();
  }
  function live() {
    ++version;
    ++requestId;
    observed = null;
    streak = [];
    frame = point = prediction = null;
    $("image").src = "/api/cam/" + $("slot").value + "/stream";
    $("badge").textContent = "● TRỰC TIẾP";
    $("stage").classList.remove("frozen");
    $("predictNote").textContent = "";
    $("x").value = $("y").value = "";
    note("Căn kẹp đúng điểm cần dạy, giữ tay đứng yên rồi chụp. Chọn tâm vật trên ảnh để lưu mẫu.");
    buttons();
    draw();
    angles();
  }
  async function select(p) {
    const id = ++requestId;
    prediction = null;
    point = p;
    if (p) [$("x").value, $("y").value] = p;
    $("predictNote").textContent = "";
    draw();
    angles();
    buttons();
    if (!p || !frame || !map.points.length) return;
    try {
      const r = await api("/api/teach/" + frame.id + "/predict?x=" + p[0] + "&y=" + p[1]);
      if (id !== requestId) return;
      prediction = r;
      $("predictNote").textContent =
        (r.method === "tested" || r.method === "nearest_snap"
          ? "Góc đã gắp ở mẫu "
          : r.method === "segment"
            ? "Ước tính giữa mẫu "
            : r.method === "affine" ? "Ước tính ngoài lưới từ mẫu " : "Từ mẫu ") +
        r.samples.map((key) => "#" + (map.points.findIndex((o) => o.id === key) + 1)).join(", ") +
        (r.auto ? " · Tự động · Nâng " + r.above_pose.join("°, ") + "°" : " · Chỉ xem trước");
      draw();
      angles();
    } catch (e) {
      if (id === requestId) $("predictNote").textContent = e.message;
    }
  }
  async function capture(withPose) {
    note("Đang chụp khung hình mới…");
    const f = await api("/api/teach/capture?" + scope() + "&with_pose=" + withPose, "POST");
    ++requestId;
    frame = f;
    alignStream();
    point = prediction = null;
    $("image").src = "data:image/jpeg;base64," + f.jpeg;
    $("badge").textContent =
      (withPose ? "ẢNH + GÓC TAY" : "XEM NỘI SUY") + (f.view?.drift ? " · ĐÃ CĂN ẢNH" : "");
    $("stage").classList.add("frozen");
    $("x").value = $("y").value = "";
    $("x").max = f.frame_size[0] - 1;
    $("y").max = f.frame_size[1] - 1;
    $("jog").open = false;
    await refresh();
    note(
      (f.center_px
        ? "Đã đánh dấu tâm vật theo YOLO. Bấm vào ảnh để chỉnh điểm. "
        : "Bấm vào ảnh để đánh dấu điểm. ") +
        (withPose ? "Chỉ lưu khi kẹp đã căn đúng điểm này." : "Chế độ xem trước không di chuyển tay."),
    );
    await select(f.center_px?.map((n, i) => Math.min(f.frame_size[i] - 1, Math.max(0, Math.round(n)))) || null);
  }
  $("overlay").onclick = (e) => {
    if (busy) return;
    if (!frame) {
      note("Chọn “Chụp ảnh + 6 góc” để dạy hoặc “Chụp để nội suy” để thử điểm.");
      return;
    }
    const r = e.target.getBoundingClientRect();
    select([
      Math.floor(((e.clientX - r.left) * e.target.width) / r.width),
      Math.floor(((e.clientY - r.top) * e.target.height) / r.height),
    ]);
  };
  for (const id of ["x", "y"])
    $(id).oninput = () => {
      const inputs = [$("x"), $("y")];
      select(
        inputs.every((e) => e.value !== "" && e.validity.valid) ? inputs.map((e) => Number(e.value)) : null,
      );
    };
  $("cancelTrial").onclick = () => {
    trial = null;
    buttons();
    draw();
    note("Đã hủy mẫu đang dạy.");
  };
  $("retakeOpen").onclick = () => run(async () => {
    const result = await api("/api/teach/trial/" + trial.id + "/open?" + scope(), "POST");
    trial.open = result.pose;
    note("Đã ghi lại. " + result.message);
  });
  $("trial").onclick = () => run(async () => {
    if (!trial) {
      const query = scope();
      if (edge) query.set("edge", edge);
      trial = await api("/api/teach/trial/start?" + query, "POST");
      $("jog").open = true;
      note("Đã ghi tâm trước khi gắp. Không di chuyển vật hoặc băng chuyền.");
    } else {
      const stage = trial.grip ? "lift" : trial.open ? "grip" : "open";
      if (stage === "lift" && !confirm("Trụ đã được nâng khỏi băng và đường gắp thông thoáng? Lưu mẫu để gắp tự động?")) return;
      const result = await api("/api/teach/trial/" + trial.id + "/" + stage + "?" + scope(), "POST");
      if (stage === "open") {
        trial.open = result.pose;
        note(result.message + " Giữ nguyên tư thế tay và chỉ đóng kẹp.");
      } else if (stage === "grip") {
        trial.grip = result.pose;
        note("Đã ghi góc gắp " + result.pose.join("°, ") + "°. Bây giờ nâng vật.");
      } else {
        const savedEdge = trial.edge;
        trial = null;
        streak = [];
        await refresh();
        if (savedEdge) {
          const next = savedEdge === "top" ? "bottom" : "top";
          edge = map.points.some(p => p.trial?.edge === next) ? null : next;
        }
        note("Đã lưu cả góc gắp và góc nâng. Kiểm tra vùng xanh trước khi chạy tự động.");
      }
    }
    draw();
  });
  $("capture").onclick = () => run(() => capture(true));
  $("preview").onclick = () => run(() => capture(false));
  $("back").onclick = () =>
    run(async () => {
      live();
      await refresh();
    });
  $("save").onclick = () =>
    run(async () => {
      if (!frame?.pose || !point) return;
      if (
        frame.outputs !== "111111" &&
        !confirm("Một số góc chưa xác nhận xung. Lưu làm mẫu tham khảo có cảnh báo?")
      )
        return;
      await api("/api/teach/" + frame.id + "/save?x=" + point[0] + "&y=" + point[1], "POST");
      live();
      await refresh();
      note("Đã lưu ảnh, điểm và 6 góc. Di chuyển tới vị trí mẫu tiếp theo.");
    });
  $("close").onclick = () => $("photo").close();
  $("stop").onclick = async () => {
    try {
      await api("/api/system/estop", "POST");
      trial = null;
      note("Đã gửi lệnh dừng khẩn cấp.", true);
      await status();
    } catch (e) {
      note("Chưa xác nhận được lệnh dừng. Kiểm tra thiết bị ngay.", true);
    }
  };
  function reset() {
    edge = null;
    if (!$("group").value.trim()) $("group").value = "Mặc định";
    blockView("Đang kiểm tra khung camera…");
    map = { points: [], triangles: [] };
    live();
    library();
    run(async () => {
      try {
        await refresh();
      } finally {
        await checkView();
      }
    });
  }
  $("slot").onchange = $("group").onchange = reset;
  joints.forEach((name, i) => {
    const row = document.createElement("div");
    row.textContent = "S" + i;
    for (const sign of [-1, 1]) {
      const b = document.createElement("button");
      b.textContent = sign < 0 ? "−" : "+";
      b.title = (sign < 0 ? "Giảm " : "Tăng ") + name;
      b.onclick = () =>
        run(async () => {
          if (frame || !ready) return;
          const grip = i === 5,
            body = grip
              ? { action: "step", delta: sign * 3 }
              : { joint: i, delta: sign * Number($("step").value) };
          const result = await api("/api/arm/" + (grip ? "gripper" : "joint"), "POST", body);
          serial.servo_angles = result.pose;
          angles();
          note("Đã chỉnh S" + i + " đến " + result.pose[i] + "°. Chờ tay ổn định trước khi chụp.");
        });
      row.append(b);
    }
    $("moves").append(row);
  });
  reset();
  status();
  setInterval(status, 2000);
  setInterval(checkView, 1100);
}
