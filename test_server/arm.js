(() => {
  const el = id => document.getElementById(id);
  const axes = ["x", "y", "z"];
  const geometryForm = el("armGeometry");
  const positionInputs = {};
  const jogButtons = [];
  const jointControls = [];
  const gripButtons = document.querySelectorAll("[data-grip]");
  const geometryFields = [
    ["shoulder_height_mm", "Từ bàn lên tâm khớp vai", 0],
    ["shoulder_offset_mm", "Lệch trục đế đến tâm khớp vai", -200],
    ["upper_mm", "Tâm vai → tâm khuỷu", 1],
    ["forearm_mm", "Tâm khuỷu → tâm cổ tay", 1],
    ["tool_mm", "Tâm cổ tay → tâm kẹp", 0],
    ["minimum_z_mm", "Z thấp nhất cho phép", 0],
  ];
  const jointNames = ["Đế", "Vai", "Khuỷu", "Cổ tay"];
  const manualJointNames = [...jointNames, "Xoay kẹp"];
  let setup = {};
  let loaded = false;
  let busy = false;
  let hardware = {};
  let sorting = false;
  let currentGrip = null;
  let currentPose = null;
  let geometryDirty = false;
  let positionPose = null;

  for (const [index, name] of manualJointNames.entries()) {
    const row = document.createElement("div");
    row.className = "arm-joint-row";
    row.innerHTML = `<span>${name}</span>
      <button class="sm" type="button" disabled aria-label="Giảm góc ${name}">−</button>
      <output aria-label="Góc hiện tại của ${name}">—</output>
      <button class="sm" type="button" disabled aria-label="Tăng góc ${name}">+</button>`;
    const [minus, plus] = row.querySelectorAll("button");
    minus.onclick = () => jogJoint(index, -Number(el("armJointStep").value));
    plus.onclick = () => jogJoint(index, Number(el("armJointStep").value));
    jointControls.push({ minus, plus, output: row.querySelector("output") });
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

  for (const [key, label, min] of geometryFields) {
    const field = document.createElement("label");
    field.innerHTML = `${label} (mm)<input name="${key}" type="number" min="${min}" step="any" required />`;
    el("armSizes").append(field);
  }

  jointNames.forEach((name, index) => {
    const row = document.createElement("tr");
    row.innerHTML = `<th scope="row">${name}</th>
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
    const canRead = loaded && !busy && !sorting && hardware.connected && hardware.belt_state === "STOPPED";
    const canJog = canRead && setup.geometry && !geometryDirty && hardware.arm_capability === "ready";
    el("armRead").disabled = el("armReadReference").disabled = !canRead;
    el("armSave").disabled = !loaded || busy || sorting;
    el("armMove").disabled = !canJog;
    jogButtons.forEach(button => { button.disabled = !canJog; });
    jointControls.forEach(({ minus, plus, output }, index) => {
      minus.disabled = plus.disabled = !canRead;
      output.value = currentPose?.[index] == null ? "—" : currentPose[index] + "°";
    });
    el("armJointStatus").textContent = !hardware.connected ? "Chờ ESP32 kết nối."
      : sorting || hardware.belt_state !== "STOPPED" ? "Dừng chu trình và băng chuyền để căn kẹp."
      : "Mỗi lần bấm chỉnh một khớp. Căn xong, quay lại lưu điểm gắp.";
    gripButtons.forEach(button => {
      const action = button.dataset.grip;
      const needsAngle = action === "open" || action === "close";
      const key = action === "open" ? "gripper_open" : "gripper_closed";
      button.disabled = !canRead || (needsAngle && setup[key] == null);
    });

    const positionStatus = el("armXYZStatus");
    if (!loaded) positionStatus.textContent = "Đang tải cấu hình.";
    else if (!hardware.connected) positionStatus.textContent = "Chờ ESP32 kết nối.";
    else if (sorting || hardware.belt_state !== "STOPPED") positionStatus.textContent = "Dừng băng chuyền để chỉnh cánh tay.";
    else if (hardware.arm_capability !== "ready" && !setup.geometry) positionStatus.textContent = "XYZ cần firmware mới và hiệu chuẩn cơ khí.";
    else if (!setup.geometry || geometryDirty) positionStatus.textContent = "Lưu hiệu chuẩn cơ khí để dùng X/Y/Z.";
    else if (hardware.arm_capability !== "ready") positionStatus.textContent = "Nạp firmware hỗ trợ XYZ để di chuyển đồng bộ.";
    else if (!positionPose) positionStatus.textContent = "Đọc vị trí hiện tại hoặc chọn một bước theo trục.";
    else positionStatus.textContent = "Vị trí tính từ góc servo ESP32 đang ra lệnh.";

    const format = angle => angle == null ? "chưa lưu" : angle + "°";
    el("armGripStatus").textContent = `Hiện tại ${format(currentGrip)} · Mở ${format(setup.gripper_open)} · Đóng ${format(setup.gripper_closed)}`;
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
    currentGrip = data.pose[5];
    positionPose = data.xyz ? data.pose.slice(0, 4) : null;
    axes.forEach(axis => {
      positionInputs[axis].value = data.xyz ? data.xyz[axis].toFixed(1) : "";
    });
  }

  function jog(move) {
    run(async () => {
      showPosition(await request("jog", move));
      notice("ESP32 đã xác nhận góc servo sau lệnh.");
    });
  }

  function jogJoint(joint, delta) {
    run(async () => {
      showPosition(await request("joint", { joint, delta }));
      notice(`ESP32 báo góc lệnh ${manualJointNames[joint]} ${currentPose[joint]}°. Quan sát tay để xác nhận chuyển động.`);
    });
  }

  el("armRead").onclick = () => run(async () => {
    showPosition(await request("position", {}));
    notice(positionPose ? "Đã đọc vị trí và góc các khớp." : "Đã đọc góc các khớp từ ESP32.");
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
      const data = await request("gripper", { action, ...(delta ? { delta } : {}) });
      setup = data.setup;
      currentPose = data.pose;
      currentGrip = data.pose[5];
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

  window.updateArmHardware = (serial, pick) => {
    if (!serial) return;
    hardware = serial;
    sorting = !!pick?.active;
    if (serial.servo_pose_reported) {
      currentPose = serial.servo_angles;
      currentGrip = serial.servo_angles[5];
      if (positionPose?.some((angle, index) => angle !== serial.servo_angles[index])) positionPose = null;
    } else {
      currentPose = null;
      currentGrip = null;
    }
    update();
  };

  run(async () => {
    setup = await request("setup");
    if (setup.geometry) loadGeometry(setup.geometry);
    loaded = true;
  });
})();
