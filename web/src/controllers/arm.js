import { setText } from "./display.js";
// Shared by /console and /teach. Editing a target never sends a motion command.
export function createPoseEditor(run, onPose) {
  const root = document.getElementById("poseEditor");
  root.innerHTML = `
    <style>
      #poseEditor { display:grid; gap:10px; min-width:0; container-type:inline-size }
      #poseEditor .poseFields {display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:8px}
      #poseEditor label {display:grid;gap:4px;min-width:0;font-size:13px}
      #poseEditor input {width:100%;min-width:0;padding:8px;font-size:16px;font-variant-numeric:tabular-nums}
      #poseEditor input:invalid {border-color:#ffab69}
      #poseEditor select {width:100%;min-width:0;max-width:100%}
      #poseEditor .poseCurrent {font-variant-numeric:tabular-nums;color:var(--teal,var(--cyan))}
      #poseEditor [role=status] {font-size:14px;overflow-wrap:anywhere}
      #poseEditor [role=status].error {color:var(--red)}
      @container (max-width: 540px) { #poseEditor .poseFields {grid-template-columns:repeat(3,minmax(0,1fr))} }
    </style>
    <strong>Đặt góc đích S0–S5</strong>
    <small>Nhập từng góc hoặc dán cả dãy vào một ô, ví dụ [77, 77, 100, 78, 90, 90].</small>
    <div class="poseFields"></div>
    <select aria-label="Điền từ tư thế có sẵn" hidden></select>
    <div class="row">
      <button type="button" id="poseRead" disabled>Lấy góc hiện tại</button>
      <button type="button" id="poseSave" disabled>Lưu tư thế</button>
      <button type="button" class="primary" id="poseMove" disabled>Di chuyển mượt</button>
    </div>
    <small>S0–S3 đi cùng nhau, sau đó xoay S4 và chỉnh kẹp S5. Kiểm tra khoảng trống trên đường đi trước khi bấm.</small>
    <small id="poseGate"></small>
    <p role="status" id="poseFeedback"></p>`;
  const find = selector => root.querySelector(selector);
  const move = find("#poseMove"), read = find("#poseRead"), save = find("#poseSave");
  const select = find("select"), feedback = find("#poseFeedback");
  const storageKey = "httm.arm.poses.v1";
  let initialized = false, permitted = false, locked = false, current = null, sources = [];
  let pasteError = false, optionKey = null;
  const valid = pose => Array.isArray(pose) && pose.length === 6 &&
    pose.every(n => Number.isInteger(n) && n >= 0 && n <= 180);
  const message = (text, error = false) => {
    feedback.textContent = text;
    feedback.classList.toggle("error", error);
  };
  const fields = ["Đế", "Vai", "Khuỷu", "Cổ tay", "Xoay kẹp", "Kẹp"].map((name, i) => {
    const label = document.createElement("label");
    label.innerHTML = `<span>S${i} · ${name}</span>
      <input type="number" min="0" max="180" step="1" required aria-label="Góc đích S${i} · ${name}">
      <small class="poseCurrent"></small>`;
    find(".poseFields").append(label);
    const input = label.querySelector("input");
    input.oninput = () => {
      initialized = true;
      pasteError = false;
      message(valid(target()) ? "" : "Nhập đủ 6 góc nguyên từ 0° đến 180°.", true);
      refresh();
    };
    input.onpaste = event => {
      const text = event.clipboardData.getData("text").trim();
      if (/^\d+$/.test(text)) return;
      event.preventDefault();
      const raw = text.replace(/°(?=[,;|\s\]]|$)/g, "").replace(/^\[(.*)\]$/s, "$1").trim();
      const parts = raw.split(/\s*[,;|]\s*|\s+/);
      if (parts.length === 1 && /^\d+$/.test(raw)) {
        input.value = raw;
        input.oninput();
      } else if (parts.every(p => /^\d+$/.test(p)) && valid(parts.map(Number))) {
        fill(parts.map(Number), "Đã điền 6 góc từ nội dung dán.");
      } else {
        pasteError = true;
        refresh();
        message("Dãy chưa hợp lệ. Cần đúng 6 góc nguyên từ 0° đến 180°. Các ô vẫn giữ giá trị cũ.", true);
      }
    };
    return input;
  });
  const target = () => fields.map(input => input.valueAsNumber);
  function refresh() {
    const pose = target();
    fields.forEach((input, i) => {
      input.disabled = locked;
      input.nextElementSibling.textContent = current ? "Hiện " + current[i] + "°" : "—";
    });
    select.disabled = locked;
    read.disabled = locked || !permitted;
    save.disabled = locked || pasteError || !valid(pose);
    move.disabled = locked || pasteError || !permitted || !current || !valid(pose) || pose.every((n,i) => n === current[i]);
  }
  function fill(pose, text) {
    if (!valid(pose)) return;
    initialized = true;
    pasteError = false;
    fields.forEach((input, i) => { input.value = pose[i]; });
    message(text);
    refresh();
  }
  function saved() {
    try {
      const data = JSON.parse(localStorage.getItem(storageKey) || "[]");
      return data.filter(p => typeof p?.name === "string" && valid(p.pose));
    } catch { return []; }
  }
  const dropPoses = [
    {name: "Thả · Bắc", pose: [31, 25, 0, 124, 90, 96]},
    {name: "Thả · Trung", pose: [56, 55, 16, 124, 90, 96]},
    {name: "Thả · Nam", pose: [71, 98, 45, 124, 90, 96]},
    {name: "Thả · ERR", pose: [80, 150, 86, 124, 90, 96]},
  ];
  function presets(items) {
    sources = items.filter(item => valid(item.pose));
    const options = [...sources, ...dropPoses, ...saved()];
    const key = JSON.stringify(options);
    if (key === optionKey) return;
    optionKey = key;
    select.replaceChildren(new Option("Điền từ tư thế có sẵn…", ""));
    for (const item of options) select.add(new Option(item.name, item.pose.join(",")));
    select.hidden = !options.length;
  }
  select.onchange = () => {
    if (!select.value) return;
    fill(select.value.split(",").map(Number), "Đã điền " + select.selectedOptions[0].text + ".");
    select.value = "";
  };
  save.onclick = () => {
    const name = prompt("Tên tư thế lưu trên trình duyệt này")?.trim();
    if (!name || !valid(target())) return;
    const list = saved();
    if (list.some(item => item.name === name) && !confirm("Ghi đè tư thế “" + name + "”?")) return;
    try {
      localStorage.setItem(storageKey, JSON.stringify([...list.filter(p => p.name !== name), {name, pose:target()}]));
      presets(sources);
      message("Đã lưu “" + name + "” trên trình duyệt này.");
    } catch { message("Trình duyệt không cho lưu tư thế.", true); }
  };
  async function submit(path, body) {
    const response = await fetch("/api/" + path, {
      method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body),
    });
    const data = await response.json();
    if (!response.ok || !valid(data.pose)) throw Error(typeof data.detail === "string" ? data.detail : "Chưa xác nhận được tư thế.");
    current = data.pose;
    onPose(data);
    return data.pose;
  }
  read.onclick = () => run(async () => {
    try { fill(await submit("arm/position", {}), "Đã điền 6 góc từ ESP32."); }
    catch (e) { message(e.message, true); }
  });
  move.onclick = () => {
    if (move.disabled) return;
    const pose = target();
    run(async () => {
      message("Đang di chuyển đến [" + pose.join(", ") + "]…");
      try {
        const result = await submit("pick/move-pose", {pose});
        if (!result.every((angle, i) => angle === pose[i])) throw Error("Góc phản hồi khác góc đích.");
        message("ESP32 đã xác nhận [" + result.join(", ") + "]°.");
      } catch (e) {
        message("Chưa xác nhận đến đích. " + e.message, true);
      }
    });
  };
  presets([]);
  return {
    presets,
    update(serial, allowed, busy, frozen = false) {
      current = serial.uart_live && serial.servo_pose_reported && valid(serial.servo_angles) ? serial.servo_angles : null;
      permitted = allowed && serial.arm_capability === "ready";
      locked = busy;
      find("#poseGate").textContent = frozen ? "Bấm Trực tiếp để di chuyển theo bộ góc đã điền."
        : busy ? "" : !permitted ? "Cần kết nối ESP32, tắt chế độ tự động và dừng băng chuyền."
        : !current ? "Bấm Lấy góc hiện tại để đọc tư thế ban đầu." : "";
      if (!initialized && current) fill(current, "");
      else refresh();
    },
  };
}

export function setupArm(bridge) {
  const el = id => document.getElementById(id);
  const axes = ["x", "y", "z"];
  const geometryForm = el("armGeometry");
  if (!geometryForm) return; // /teach uses only the shared pose editor.
  const positionInputs = {};
  const jogButtons = [];
  const jointControls = [];
  const gripButtons = document.querySelectorAll("[data-grip]");
  const geometryFields = [
    ["shoulder_height_mm", "H · Mặt bàn → tâm vai", 0, 1000],
    ["shoulder_offset_mm", "d0 · Trục đế → tâm vai theo +R", -200, 200],
    ["upper_mm", "L1 · Tâm vai → tâm khuỷu", 0, 1000],
    ["forearm_mm", "L2 · Tâm khuỷu → tâm cổ tay", 0, 1000],
    ["tool_mm", "L3 · Tâm cổ tay → tâm kẹp", 0, 500],
    ["minimum_z_mm", "Zmin · Độ cao tối thiểu của tâm kẹp", 0, 1000],
  ];
  const jointNames = ["Đế", "Vai", "Khuỷu", "Cổ tay"];
  const manualJointNames = [...jointNames, "Xoay kẹp"];
  const motions = ["Xoay trái/phải", "Nâng/hạ", "Gập/duỗi", "Ngẩng/cúi", "Xoay ngàm"];
  let setup = {};
  let loaded = false;
  let busy = false;
  let hardware = {};
  let currentPose = null;
  let activeJoint = null;
  let geometryDirty = false;
  let positionPose = null;

  for (const [index, name] of manualJointNames.entries()) {
    const row = document.createElement("div");
    row.className = "arm-joint-row";
    row.innerHTML = `<div class="joint-name"><strong>S${index} · ${name}</strong>
      <small>${motions[index]}</small>
      <meter min="0" max="180" value="0" aria-label="${name} trong dải 0 đến 180 độ" hidden></meter></div>
      <button class="sm" type="button" disabled aria-label="Giảm góc ${name}">−</button>
      <output aria-label="Góc hiện tại của ${name}">—</output>
      <button class="sm" type="button" disabled aria-label="Tăng góc ${name}">+</button>`;
    const [minus, plus] = row.querySelectorAll("button");
    minus.onclick = () => jogJoint(index, -Number(el("armJointStep").value));
    plus.onclick = () => jogJoint(index, Number(el("armJointStep").value));
    jointControls.push({ row, minus, plus, output: row.querySelector("output"), meter: row.querySelector("meter") });
    el("armJointJog").append(row);
  }

  for (const axis of axes) {
    const letter = axis.toUpperCase();
    const row = document.createElement("div");
    row.className = "arm-jog-row";
    row.innerHTML = `<label for="arm-${axis}">${letter}</label>
      <button class="sm" type="button" disabled aria-label="Giảm ${letter}">${letter}−</button>
      <input id="arm-${axis}" type="number" step="any" placeholder="mm" />
      <button class="sm" type="button" disabled aria-label="Tăng ${letter}">${letter}+</button>`;
    const [minus, plus] = row.querySelectorAll("button");
    minus.onclick = () => jog({ axis, delta_mm: -Number(el("armStep").value) });
    plus.onclick = () => jog({ axis, delta_mm: Number(el("armStep").value) });
    jogButtons.push(minus, plus);
    positionInputs[axis] = row.querySelector("input");
    el("armAxes").append(row);
  }

  for (const [key, label, min, max] of geometryFields) {
    const field = document.createElement("label");
    field.innerHTML = `${label} (mm)<small>${key}</small><input name="${key}" type="number" min="${min}" max="${max}" step="any" required />`;
    el("armSizes").append(field);
  }

  jointNames.forEach((name, index) => {
    const row = document.createElement("tr");
    row.innerHTML = `<th scope="row">S${index} · ${name} (θ${index})</th>
      <td><input name="j${index}_servo_reference" aria-label="${name} góc servo tại mốc" type="number" readonly /></td>
      <td><input name="j${index}_physical_reference" aria-label="${name} góc vật lý tại mốc" type="number" required min="-180" max="180" step="any" /></td>
      <td><select name="j${index}_direction" aria-label="${name} chiều khớp" required>
        <option value="">Chọn</option><option value="1">Thuận (+)</option><option value="-1">Ngược (−)</option>
      </select></td>
      <td><input name="j${index}_minimum" aria-label="${name} góc servo nhỏ nhất" type="number" required min="0" max="180" /></td>
      <td><input name="j${index}_maximum" aria-label="${name} góc servo lớn nhất" type="number" required min="0" max="180" /></td>`;
    el("armJoints").append(row);
  });

  async function request(path, body) {
    const response = await fetch("/api/arm/" + path, {
      method: body === undefined ? "GET" : "POST",
      cache: "no-store",
      ...(body === undefined ? {} : { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
    });
    const data = await response.json();
    if (!response.ok) {
      const detail = Array.isArray(data.detail) ? data.detail[0]?.msg : data.detail;
      throw new Error(detail || "ESP32 hoặc máy chủ chưa phản hồi.");
    }
    return data;
  }

  function notice(message, error = false) {
    const element = el("armNotice");
    element.textContent = message;
    element.classList.toggle("error", error);
  }

  const editor = createPoseEditor(run, data => {
    activeJoint = null;
    hardware.servo_angles = data.pose;
    hardware.servo_pose_reported = true;
    showPosition(data);
  });

  function update() {
    const safety = !loaded ? "Đang tải cấu hình cánh tay."
      : !hardware.connected ? "Kết nối ESP32 để điều khiển tay và kẹp."
      : !hardware.uart_live ? "Chờ ESP32 phản hồi qua UART."
      : hardware.belt_state === "RUNNING" ? "Tay đang khóa vì băng chuyền đang chạy. Bấm Dừng băng chuyền ở Bước 3."
      : hardware.belt_state !== "STOPPED" ? "Chờ ESP32 xác nhận băng chuyền đã dừng."
      : "";
    const canRead = !busy && !safety;
    editor.update(hardware, canRead, busy);
    const canJog = canRead && setup.geometry && !geometryDirty && hardware.arm_capability === "ready";
    el("armRead").disabled = el("armReadReference").disabled = el("armHome").disabled = !canRead;
    el("armMove").disabled = !canJog;
    jogButtons.forEach(button => { button.disabled = !canJog; });
    const format = angle => angle == null ? "—" : angle + "°";
    jointControls.forEach(({ row, minus, plus, output, meter }, index) => {
      minus.disabled = plus.disabled = !canRead;
      const angle = currentPose?.[index];
      output.value = format(angle);
      meter.hidden = angle == null;
      meter.value = angle ?? 0;
      row.classList.toggle("active", index === activeJoint);
    });
    for (let index = 0; index < 6; index++) {
      setText("robotAngle" + index, format(currentPose?.[index]));
      el("robotJoint" + index).classList.toggle("active", index === activeJoint);
    }
    setText("armJointStatus", safety || (busy ? "Đang chờ ESP32 xác nhận thao tác." : "Băng chuyền đã dừng. Chọn một khớp để nhích từng bước."), safety ? "warn" : "");
    gripButtons.forEach(button => {
      const action = button.dataset.grip;
      const needsAngle = action === "open" || action === "close";
      const key = action === "open" ? "gripper_open" : "gripper_closed";
      button.disabled = !canRead || (needsAngle && setup[key] == null);
    });

    setText("armXYZStatus", safety || (busy ? "Đang chờ ESP32." : !setup.geometry || geometryDirty
      ? "Lưu hiệu chuẩn cơ khí để dùng X/Y/Z." : hardware.arm_capability !== "ready"
        ? "Chờ firmware hỗ trợ XYZ xác nhận ARM:CAPS." : !positionPose
          ? "Đọc góc hiện tại hoặc chọn một bước theo trục." : "Vị trí tính từ góc servo ESP32 đang ra lệnh."));
    setText("armGeometryBadge", !loaded ? "Đang tải" : geometryDirty ? "Có thay đổi" : setup.geometry ? "Đã hiệu chuẩn" : "Chưa hiệu chuẩn",
      setup.geometry && !geometryDirty ? "ok" : "warn");
    const missingReference = jointNames.some((_, index) => !geometryForm.elements[`j${index}_servo_reference`].value);
    el("armSave").disabled = !loaded || busy || missingReference;
    setText("armCalStatus", !loaded ? "Đang tải cấu hình." : missingReference ? "Lấy góc servo tại mốc để bật lưu." : "");
    setText("gripOpen", format(setup.gripper_open));
    setText("gripCurrent", format(currentPose?.[5]));
    setText("gripClose", format(setup.gripper_closed));
    const missingGrip = [
      setup.gripper_open == null ? "mở" : null,
      setup.gripper_closed == null ? "đóng" : null,
    ].filter(Boolean);
    setText("armGripStatus", safety || (missingGrip.length ? "Dạy góc " + missingGrip.join(" và ") + " để dùng nút tương ứng." : ""));
  }

  async function run(action) {
    if (busy) return;
    busy = true;
    notice("");
    update();
    try {
      await action();
    } catch (error) {
      notice(error.message, true);
    } finally {
      busy = false;
      update();
    }
  }

  function showPosition(data) {
    currentPose = data.pose;
    positionPose = data.xyz ? data.pose.slice(0, 4) : null;
    axes.forEach(axis => {
      positionInputs[axis].value = data.xyz ? data.xyz[axis].toFixed(1) : "";
    });
  }

  function jog(move) {
    run(async () => {
      activeJoint = null;
      showPosition(await request("jog", move));
      notice("ESP32 đã xác nhận góc servo sau lệnh.");
    });
  }

  function jogJoint(joint, delta) {
    run(async () => {
      activeJoint = joint;
      update();
      showPosition(await request("joint", { joint, delta }));
      notice(`ESP32 báo góc lệnh ${manualJointNames[joint]} ${currentPose[joint]}°. Quan sát tay để xác nhận chuyển động.`);
    });
  }

  el("armRead").onclick = () => run(async () => {
    showPosition(await request("position", {}));
    notice(positionPose ? "Đã đọc vị trí và góc các khớp." : "Đã đọc góc các khớp từ ESP32.");
  });

  el("armHome").onclick = () => run(async () => {
    activeJoint = null;
    showPosition(await request("home", {}));
    notice("ESP32 đã báo tư thế HOME.");
  });

  el("armMove").onclick = () => {
    const target = {};
    for (const axis of axes) {
      const value = positionInputs[axis].valueAsNumber;
      if (!Number.isFinite(value)) {
        notice("Nhập đủ X, Y và Z.", true);
        return;
      }
      target[axis] = value;
    }
    jog({ target });
  };

  gripButtons.forEach(button => {
    button.onclick = () => run(async () => {
      const action = button.dataset.grip;
      const delta = Number(button.dataset.delta);
      activeJoint = 5;
      update();
      const data = await request("gripper", { action, ...(delta ? { delta } : {}) });
      setup = data.setup;
      currentPose = data.pose;
      notice(action === "save_open" ? "Đã lưu góc mở." : action === "save_closed" ? "Đã lưu góc đóng." : "ESP32 đã xác nhận góc kẹp.");
    });
  });

  function loadGeometry(geometry) {
    for (const [key] of geometryFields) geometryForm.elements[key].value = geometry[key];
    geometry.joints.forEach((joint, index) => {
      for (const [key, value] of Object.entries(joint)) {
        geometryForm.elements[`j${index}_${key}`].value = value;
      }
    });
  }

  geometryForm.oninput = () => {
    geometryDirty = true;
    positionPose = null;
    update();
  };

  el("armReadReference").onclick = () => run(async () => {
    const data = await request("position", {});
    showPosition(data);
    for (let index = 0; index < jointNames.length; index++) {
      geometryForm.elements[`j${index}_servo_reference`].value = data.pose[index];
    }
    geometryDirty = true;
    notice("Đã lấy góc lệnh tại mốc. Nhập các góc vật lý đo ở chính tư thế này.");
  });

  geometryForm.onsubmit = event => {
    event.preventDefault();
    run(async () => {
      const geometry = {};
      for (const [key] of geometryFields) geometry[key] = geometryForm.elements[key].valueAsNumber;
      if (!(geometry.upper_mm > 0 && geometry.forearm_mm > 0)) {
        throw new Error("Chiều dài L1 và L2 phải lớn hơn 0 mm.");
      }
      geometry.joints = jointNames.map((name, index) => {
        const get = key => geometryForm.elements[`j${index}_${key}`].value;
        if (get("servo_reference") === "") throw new Error("Lấy góc servo tại mốc trước khi lưu.");
        return Object.fromEntries(
          ["servo_reference", "physical_reference", "direction", "minimum", "maximum"]
            .map(key => [key, Number(get(key))]),
        );
      });
      setup = await request("geometry", geometry);
      geometryDirty = false;
      positionPose = null;
      notice("Đã lưu hiệu chuẩn XYZ.");
    });
  };

  bridge.updateArmHardware = serial => {
    if (!serial) return;
    hardware = serial;
    if (serial.uart_live && serial.servo_pose_reported) {
      currentPose = serial.servo_angles;
      if (positionPose?.some((angle, index) => angle !== serial.servo_angles[index])) positionPose = null;
    } else {
      currentPose = null;
      positionPose = null;
      activeJoint = null;
    }
    update();
  };

  let setupPending = false;
  async function refreshSetup() {
    if (busy || setupPending) return;
    setupPending = true;
    try {
      const latest = await request("setup");
      if (busy) return;
      if (!geometryDirty && JSON.stringify(latest.geometry) !== JSON.stringify(setup.geometry)) {
        geometryForm.reset();
        if (latest.geometry) loadGeometry(latest.geometry);
        positionPose = null;
      }
      setup = latest;
      loaded = true;
    } catch (error) {
      if (!loaded) notice(error.message, true);
    } finally {
      setupPending = false;
      update();
    }
  }
  refreshSetup();
  setInterval(refreshSetup, 8000);
}
