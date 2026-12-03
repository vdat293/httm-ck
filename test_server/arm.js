(() => {
  const el = id => document.getElementById(id);
  const axes = ["x", "y", "z"];
  const geometryForm = el("armGeometry");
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

  function update() {
    const safety = !loaded ? "Đang tải cấu hình cánh tay."
      : !hardware.connected ? "Kết nối ESP32 để điều khiển tay và kẹp."
      : !hardware.uart_live ? "Chờ ESP32 phản hồi qua UART."
      : hardware.belt_state === "RUNNING" ? "Tay đang khóa vì băng chuyền đang chạy. Bấm Dừng băng chuyền ở Bước 3."
      : hardware.belt_state !== "STOPPED" ? "Chờ ESP32 xác nhận băng chuyền đã dừng."
      : "";
    const canRead = !busy && !safety;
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

  window.updateArmHardware = serial => {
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
})();
