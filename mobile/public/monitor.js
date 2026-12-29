const $ = id => document.getElementById(id);
const app = globalThis.stationClient;
const roleNames = { admin: "Chủ quản", manager: "Quản lý", viewer: "Nhân viên · Chỉ xem", disabled: "Đã khóa" };
const zones = { BAC: "Miền Bắc", TRUNG: "Miền Trung", NAM: "Miền Nam", ERROR: "Cần kiểm tra", ERR: "Khay lỗi", PENDING: "Chờ đọc mã" };
const outcomes = { success: "Thành công", failed: "Gắp hụt", interrupted: "Gián đoạn", unverified: "Chưa xác minh", pending: "Đang gắp" };
const states = { MANUAL_REVIEW: "Chờ xử lý", RESOLVED: "Đã xử lý", SORTED: "Đã phân loại", DECODED: "Đã đọc mã", PICK_FAILED: "Gắp chưa đạt" };
const reasons = { UNREADABLE: "Không đọc được mã", INVALID_ZONE: "Chưa xác định miền", DAMAGED: "Hàng hỏng", CONFLICT_CODES: "Nhiều mã không khớp" };
const buttons = document.querySelectorAll("[data-zone]");
const clock = new Intl.DateTimeFormat("vi-VN", { timeStyle: "medium", timeZone: "Asia/Ho_Chi_Minh" });
const stamp = value => new Date(typeof value === "number" ? value * 1000 : value)
  .toLocaleString("vi-VN", { timeZone: "Asia/Ho_Chi_Minh" });
let user, page = "home", timer, poll, recent = [], filter = "", lastErrors, latestError;
let watchId = 0, watchTimers = [], watchSlot = 0, watchPicked = false, watchPaused = false, watchUrl;
let cursor, filters, generation = 0, current, stream, scanned, cameraId = 0;

function write(id, value, style = "") {
  const element = $(id);
  if (element.textContent !== value) element.textContent = value;
  element.className = style;
}

function node(tag, text, style = "") {
  const element = document.createElement(tag);
  element.textContent = text;
  element.className = style;
  return element;
}

async function request(url, options = {}) {
  if (app) return app.request(url.startsWith("/api/") ? url : "/mobile/" + url, options);
  const response = await fetch(url, { cache: "no-store", signal: AbortSignal.timeout(10000),
    ...options, headers: { "X-Station": "mobile", ...options.headers } });
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(typeof data.detail === "string" ? data.detail : "Kiểm tra lại thông tin.");
    error.status = response.status;
    throw error;
  }
  return data;
}

const json = (url, method, body) => request(url, {
  method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
});

function stopCamera() {
  cameraId++;
  stream?.getTracks().forEach(track => track.stop());
  stream = null;
  $("video").srcObject = null;
  $("finder").hidden = true;
  $("openCamera").disabled = false;
}

function clearItem() {
  stopCamera();
  current = scanned = null;
  $("item").hidden = true;
  $("resolution").reset();
  $("photo").removeAttribute("src");
  $("photo").hidden = true;
  $("facts").replaceChildren();
  $("audit").replaceChildren();
  write("detailTitle", "");
  write("detailMessage", "");
  write("rescanMessage", "");
}

const canReadLine = () => ["admin", "manager"].includes(user?.role);

function hideFrame(message) {
  $("watchFrame").hidden = true;
  $("watchFrame").removeAttribute("src");
  if (watchUrl) URL.revokeObjectURL(watchUrl);
  watchUrl = null;
  $("watchTime").textContent = "";
  write("watchNote", message);
}

function watchFull(full) {
  $("watchStage").classList.toggle("full", full);
  document.body.classList.toggle("watching", full);
  $("watchZoom").textContent = full ? "Thu nhỏ" : "Toàn màn hình";
}

function stopWatch() {
  watchId++;
  watchTimers.forEach(clearTimeout);
  watchTimers = [];
  watchFull(false);
  hideFrame("");
  write("watchFault", "");
}

function startWatch() {
  const id = ++watchId;
  watchTimers.forEach(clearTimeout);
  $("watchPause").textContent = watchPaused ? "Tiếp tục" : "Tạm dừng";
  for (const button of document.querySelectorAll("[data-camera]")) {
    const selected = Number(button.dataset.camera) === watchSlot;
    button.setAttribute("aria-pressed", String(selected));
    button.classList.toggle("primary", selected);
  }
  hideFrame(watchPaused ? "Đã tạm dừng hình." : "Đang tải hình…");
  watchTimers = [canReadLine() ? setTimeout(watchStatus, 0, id) : 0, watchPaused ? 0 : setTimeout(watchFrame, 0, id)];
}

async function watchStatus(id) {
  try {
    const data = await request("/api/line/status");
    if (id !== watchId) return;
    write("watchMode", { box: "Hộp IR · Tự động", pick: "Gắp tự động" }[data.mode]
      || (data.observing ? "Đang đọc mã" : "Đang nghỉ"));
    write("watchFault", data.fault || "", "error");
    // Start on a working camera, then respect the user's choice.
    if (!watchPicked && !data.cameras[watchSlot]?.active && data.cameras[1 - watchSlot]?.active) {
      watchPicked = true;
      watchSlot = 1 - watchSlot;
      return startWatch();
    }
  } catch (error) {
    if (id !== watchId) return;
    if (error.status === 401) return signOut(error.message);
    write("watchMode", "Chưa rõ");
    write("watchFault", "");
  }
  watchTimers[0] = setTimeout(watchStatus, 1500, id);
}

async function stationFrame(slot) {
  const path = "/api/line/frame/" + slot;
  if (app) return app.image(path);
  const response = await fetch(path, { cache: "no-store", signal: AbortSignal.timeout(8500),
    headers: { "X-Station": "mobile" } });
  if (!response.ok) throw Object.assign(new Error("Không có hình."), { status: response.status });
  return URL.createObjectURL(await response.blob());
}

async function watchFrame(id) {
  let pause = 250;
  // The app's control panel covers this page and loads its own frames.
  if (!document.body.classList.contains("operating")) {
    const expiry = setTimeout(() => { if (id === watchId) hideFrame("Chờ hình mới từ trạm…"); }, 1800);
    try {
      const src = await stationFrame(watchSlot);
      if (id !== watchId) {
        if (!app) URL.revokeObjectURL(src);
        return;
      }
      $("watchFrame").src = src;
      $("watchFrame").hidden = false;
      if (watchUrl) URL.revokeObjectURL(watchUrl);
      watchUrl = app ? null : src;
      write("watchNote", "");
      $("watchTime").textContent = "Camera " + (watchSlot + 1) + " · " + clock.format(new Date());
    } catch (error) {
      if (id !== watchId) return;
      if (error.status === 401) return signOut(error.message);
      // Viewers cannot read camera states, so try the other camera once.
      if (error.status === 409 && !watchPicked && !canReadLine()) {
        watchPicked = true;
        watchSlot = 1 - watchSlot;
        return startWatch();
      }
      hideFrame(error.status === 403 ? "Trạm chưa cho tài khoản này xem camera." : error.status === 409 ? "Camera " + (watchSlot + 1) + " chưa có hình. Kiểm tra camera tại trạm."
        : "Gián đoạn hình ảnh. Đang thử lại…");
      pause = 1000;
    } finally { clearTimeout(expiry); }
  }
  if (id === watchId) watchTimers[1] = setTimeout(watchFrame, pause, id);
}

for (const button of document.querySelectorAll("[data-camera]")) button.onclick = () => {
  watchPicked = true;
  watchSlot = Number(button.dataset.camera);
  watchPaused = false;
  startWatch();
};
$("watchPause").onclick = () => { watchPaused = !watchPaused; startWatch(); };
$("watchZoom").onclick = () => watchFull(!$("watchStage").classList.contains("full"));
document.addEventListener("keydown", event => { if (event.key === "Escape") watchFull(false); });

function suspend() {
  app?.pause();
  stopWatch();
  clearTimeout(timer);
  poll?.abort();
  poll = null;
  generation++;
  stopCamera();
  $("report").hidden = true;
  $("refresh").disabled = false;
  write("connection", "Đang kết nối…");
}

function signOut(reason = "") {
  suspend();
  app?.signedOut();
  closeAccounts();
  user = lastErrors = null;
  recent = [];
  filter = "";
  page = "home";
  watchSlot = 0;
  watchPicked = watchPaused = false;
  $("watch").hidden = true;
  clearItem();
  $("history").hidden = $("detail").hidden = true;
  $("filters").reset();
  $("search").value = $("password").value = "";
  $("records").replaceChildren();
  $("recent").replaceChildren();
  $("logout").hidden = $("network").hidden = true;
  $("login").hidden = false;
  write("loginError", reason, "error");
}

$("credentials").onsubmit = async event => {
  event.preventDefault();
  const button = event.currentTarget.querySelector("button");
  button.disabled = true;
  try {
    await json("login", "POST", { name: $("username").value, password: $("password").value });
    $("password").value = "";
    $("login").hidden = true;
    $("network").hidden = false;
    refresh();
  } catch (error) {
    write("loginError", error.status ? error.message : "Không kết nối được với trạm.", "error");
  } finally { button.disabled = false; }
};

function closeAccounts() {
  $("accountPanel").hidden = $("adminForm").hidden = true;
  $("accountToggle").setAttribute("aria-expanded", "false");
  $("passwordForm").reset();
  $("adminForm").reset();
  $("directory").replaceChildren();
  write("passwordError", "");
  write("accountResult", "");
}

$("passwordForm").onsubmit = async event => {
  event.preventDefault();
  const password = $("newSecret").value;
  if (password !== $("confirmSecret").value) return write("passwordError", "Hai mật khẩu mới chưa khớp.", "error");
  try {
    await json("password", "POST", { current: $("oldSecret").value, password });
    signOut();
    write("loginError", "Đã đổi mật khẩu. Vui lòng đăng nhập lại.", "ok");
  } catch (error) { write("passwordError", error.message, "error"); }
};

function selectAccount() {
  const selected = $("directory").selectedOptions[0];
  $("nameField").hidden = $("newUser").disabled = !!selected?.value;
  $("role").value = selected?.dataset.role || "viewer";
  $("role").querySelector('[value="disabled"]').disabled = !selected?.value;
  $("role").onchange();
  $("newUser").value = $("resetSecret").value = "";
  write("accountResult", "");
}
$("directory").onchange = selectAccount;
$("role").onchange = () => {
  $("resetField").hidden = $("resetSecret").disabled = $("role").value === "disabled";
};

async function loadAccounts() {
  const owner = user;
  const items = await request("accounts");
  if ($("accountPanel").hidden || owner.name !== user?.name || user.role !== "admin") return;
  $("directory").replaceChildren(new Option("Tạo tài khoản mới", ""));
  for (const item of items) {
    const option = new Option(item.name + " · " + roleNames[item.role], item.name);
    option.dataset.role = item.role;
    option.disabled = item.name === user.name;
    $("directory").add(option);
  }
  selectAccount();
  $("adminForm").hidden = false;
}

$("accountToggle").onclick = async () => {
  if (!$("accountPanel").hidden) return closeAccounts();
  $("accountPanel").hidden = false;
  $("accountToggle").setAttribute("aria-expanded", "true");
  if (user.role === "admin") {
    try { await loadAccounts(); }
    catch (error) { write("passwordError", error.message, "error"); }
  }
};

$("adminForm").onsubmit = async event => {
  event.preventDefault();
  const name = $("directory").value || $("newUser").value.trim().toLowerCase();
  const role = $("role").value;
  if (!$("directory").value && [...$("directory").options].some(option => option.value === name)) {
    return write("accountResult", "Tên đã tồn tại. Chọn tài khoản trong danh sách để thay đổi.", "error");
  }
  if (!confirm("Lưu " + name + " với quyền " + roleNames[role] + "?")) return;
  try {
    await json("accounts", "POST", { name, role, password: role === "disabled" ? "" : $("resetSecret").value });
    $("resetSecret").value = "";
    await loadAccounts();
    write("accountResult", "Đã cập nhật " + name + ".", "ok");
  } catch (error) { write("accountResult", error.message, "error"); }
};

$("logout").onclick = async () => {
  $("logout").disabled = true;
  suspend();
  try {
    await request("logout", { method: "POST", keepalive: true });
    signOut();
  } catch {
    suspend();
    write("connection", "Chưa đăng xuất được. Kết nối lại và thử đăng xuất lần nữa.", "error");
  } finally { $("logout").disabled = false; }
};

function showList() {
  const query = $("search").value.trim().toUpperCase();
  $("reset").hidden = !filter && !query;
  for (const button of buttons) button.setAttribute("aria-pressed", String(filter === button.dataset.zone));
  const rows = recent.filter(item => (!filter || item.zone === filter)
    && String(item.code || "").toUpperCase().includes(query));
  $("empty").textContent = rows.length ? "" : recent.length ? "Không tìm thấy mã phù hợp." : "Chưa có lượt quét.";
  $("recent").replaceChildren(...rows.map(item => {
    const row = document.createElement("li");
    row.append(node("time", clock.format(new Date(item.at * 1000))), node("strong", item.code || "Kiện #" + item.number),
      node("span", zones[item.zone], item.zone === "ERROR" ? "error" : ""));
    return row;
  }));
}
for (const button of buttons) button.onclick = () => {
  filter = filter === button.dataset.zone ? "" : button.dataset.zone;
  showList();
};
$("search").oninput = showList;
$("reset").onclick = () => { $("search").value = filter = ""; showList(); };

function navigate(next, keep = false) {
  generation++;
  clearItem();
  stopWatch();
  page = next;
  $("live").hidden = page !== "home";
  $("watch").hidden = page !== "watch";
  $("history").hidden = true;
  $("detail").hidden = true;
  for (const name of ["home","watch","history","error"]) $(name + "Tab").setAttribute("aria-pressed", String(page === name));
  $("alert").hidden = page === "error" || !lastErrors;
  if (page === "watch") startWatch();
  else if (page !== "home") {
    if (!keep) $("filters").reset();
    $("history").hidden = false;
    $("regionLabel").hidden = page === "error";
    write("historyTitle", page === "error" ? "Kiện chờ xử lý" : "Lịch sử bưu kiện");
    loadHistory();
  }
  window.scrollTo(0, 0);
}

for (const name of ["home","watch","history","error"]) $(name + "Tab").onclick = () => navigate(name);
$("alert").onclick = () => navigate("error");
$("back").onclick = () => navigate(page, true);
$("filters").onsubmit = event => { event.preventDefault(); loadHistory(); };
$("filters").onreset = () => {
  if (!$("history").hidden) queueMicrotask(() => { if (user && !$("history").hidden) loadHistory(); });
};
$("more").onclick = () => loadHistory(true);

async function loadHistory(append = false) {
  const version = ++generation;
  if (!append) {
    filters = new URLSearchParams();
    if ($("query").value.trim()) filters.set("search", $("query").value.trim());
    if ($("day").value) filters.set("day", $("day").value);
    if (page === "error") filters.set("pending", "true");
    else if ($("region").value) filters.set("zone", $("region").value);
    $("records").replaceChildren();
  }
  const params = new URLSearchParams(filters);
  if (append && cursor) params.set("before", cursor);
  $("more").hidden = true;
  write("result", "Đang tra cứu…", "muted");
  try {
    const data = await request("history?" + params);
    if (version !== generation) return;
    for (const item of data.items) {
      const li = document.createElement("li");
      const button = document.createElement("button");
      const row = node("div", "", "row");
      row.append(node("strong", item.code || "Kiện #" + item.id), node("span", zones[item.zone], item.zone === "ERROR" ? "error" : ""));
      const status = item.status === "MANUAL_REVIEW" ? reasons[item.reason] || "Chờ xử lý" : states[item.status] || item.status;
      button.append(row, node("small", stamp(item.at) + " · " + status));
      button.onclick = () => openItem(item.id);
      li.append(button);
      $("records").append(li);
    }
    cursor = data.next;
    $("more").hidden = !cursor;
    write("result", $("records").children.length ? "" : "Không có kiện phù hợp.", "muted");
  } catch (error) {
    if (version !== generation) return;
    if (error.status === 401) return signOut(error.message);
    write("result", "Tra cứu thất bại. Thử lại khi có kết nối.", "error");
    $("more").hidden = !append;
  }
}

async function openItem(id, message = "") {
  const version = ++generation;
  clearItem();
  $("history").hidden = true;
  $("detail").hidden = false;
  write("detailTitle", "Đang tải kiện…");
  window.scrollTo(0, 0);
  try {
    const item = await request("history/" + id);
    if (version !== generation) return;
    current = item;
    write("detailTitle", item.code || "Kiện #" + id);
    write("detailMessage", message, message.includes("đã được") ? "error" : "ok");
    const facts = [["Thời gian quét", stamp(item.at)], ["Khu vực", zones[item.zone]],
      ["Nhận diện", reasons[item.reason] || item.method], ["Trạng thái", states[item.status] || item.status]];
    for (const [label, value] of facts) {
      const line = document.createElement("div");
      line.append(node("dt", label), node("dd", value));
      $("facts").append(line);
    }
    const canEdit = ["admin", "manager"].includes(user.role);
    if (item.has_photo && canEdit) {
      const path = "history/" + id + "/photo";
      const src = app ? await app.image("/mobile/" + path).catch(() => "") : path;
      if (version !== generation) return;
      if (src) $("photo").src = src;
      $("photo").hidden = !src;
      $("noPhoto").textContent = src ? "" : "Không thể tải ảnh.";
    } else $("noPhoto").textContent = canEdit ? "Không có ảnh lưu." : "Ảnh chỉ dành cho chủ quản và quản lý.";
    for (const pick of item.picks) {
      $("audit").append(node("p", stamp(pick.started) + " · " + outcomes[pick.outcome] + " · " + zones[pick.zone]));
    }
    for (const edit of item.edits) {
      $("audit").append(node("h3", (edit.method === "automatic" ? "Đọc lại · " : "Đã xử lý · ") + edit.username),
        node("p", stamp(edit.at) + " · " + ({ rescan: "Quét lại", automatic: "Tự động", manual: "Thủ công" })[edit.method]),
        node("p", (edit.old_code || "Chưa rõ mã") + " · " + zones[edit.old_zone] + " → " +
          (edit.new_code || "Chưa rõ mã") + " · " + zones[edit.new_zone]), node("p", edit.note));
    }
    $("resolution").hidden = !canEdit || item.status !== "MANUAL_REVIEW";
    $("code").value = item.code || "";
    $("save").disabled = false;
    $("item").hidden = false;
  } catch (error) {
    if (version !== generation) return;
    if (error.status === 401) return signOut(error.message);
    write("detailTitle", "Không tải được kiện.");
  }
}

$("resolution").onsubmit = async event => {
  event.preventDefault();
  if (!current || $("save").disabled) return;
  const item = current;
  stopCamera();
  $("save").disabled = true;
  const code = $("code").value.trim();
  const body = { code, version: item.version, zone: $("zone").value, note: $("note").value.trim(),
    method: scanned && scanned === code ? "rescan" : "manual" };
  try {
    await json("history/" + item.id + "/resolve", "PATCH", body);
    if (current !== item) return;
    await openItem(item.id, "Đã lưu kết quả xử lý.");
    refresh();
  } catch (error) {
    if (current !== item) return;
    if (error.status === 401) return signOut(error.message);
    if (error.status === 409) return openItem(item.id, error.message);
    write("detailMessage", error.status ? error.message : "Chưa xác nhận được kết quả. Tải lại kiện để kiểm tra.", "error");
    $("save").disabled = false;
  }
};

$("openCamera").onclick = async () => {
  const id = ++cameraId;
  $("openCamera").disabled = true;
  try {
    const media = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: "environment" } }, audio: false });
    if (id !== cameraId) return media.getTracks().forEach(track => track.stop());
    stream = media;
    $("finder").hidden = false;
    $("video").srcObject = media;
    await $("video").play();
    write("rescanMessage", "Đưa một tem vào giữa ảnh rồi bấm Đọc mã.");
  } catch {
    if (id !== cameraId) return;
    stopCamera();
    write("rescanMessage", "Chưa mở được camera. Kiểm tra quyền camera, HTTPS hoặc chọn ảnh tem.", "error");
  }
};
$("cancel").onclick = stopCamera;
$("choose").onclick = () => { stopCamera(); $("file").click(); };
$("file").onchange = async () => {
  const file = $("file").files[0];
  $("file").value = "";
  if (!file) return;
  const url = URL.createObjectURL(file);
  const item = current;
  try {
    const image = new Image();
    image.src = url;
    await image.decode();
    if (item === current) await scanPhoto(image, image.naturalWidth, image.naturalHeight);
  } catch {
    write("rescanMessage", "Không mở được ảnh. Hãy chọn ảnh khác.", "error");
  } finally { URL.revokeObjectURL(url); }
};
$("capture").onclick = () => scanPhoto($("video"), $("video").videoWidth, $("video").videoHeight);

async function scanPhoto(source, width, height) {
  const item = current;
  if (!item || !width || !height) return;
  const id = ++cameraId;
  const canvas = document.createElement("canvas");
  const ratio = Math.min(1, 1440 / Math.max(width,height));
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  canvas.getContext("2d").drawImage(source, 0, 0, canvas.width, canvas.height);
  write("rescanMessage", "Đang đọc tem…");
  $("capture").disabled = $("save").disabled = true;
  try {
    const body = await new Promise(resolve => canvas.toBlob(resolve, "image/jpeg", 0.87));
    if (item !== current || id !== cameraId) return;
    const data = await request("rescan", { method: "POST", body, headers: { "Content-Type": "image/jpeg" } });
    if (item !== current || id !== cameraId) return;
    $("code").value = scanned = data.code;
    $("zone").value = data.zone || "";
    stopCamera();
    write("rescanMessage", data.zone ? "Đã đọc tem. Kiểm tra mã và miền trước khi lưu." : "Đã đọc mã. Hãy chọn miền thủ công.", "ok");
  } catch (error) {
    if (error.status === 401) return signOut(error.message);
    if (item === current && id === cameraId) write("rescanMessage", error.status ? error.message : "Không gửi được ảnh.", "error");
  } finally {
    $("capture").disabled = false;
    if (item === current) $("save").disabled = false;
  }
}

function render(data) {
  app?.update(data);
  const changed = user?.name !== data.user.name || user?.role !== data.user.role;
  user = data.user;
  $("network").hidden = $("logout").hidden = false;
  $("login").hidden = true;
  if (changed) closeAccounts();
  $("identity").textContent = user.name + " · " + roleNames[user.role];
  $("operate").hidden = !["admin", "manager"].includes(user.role);
  write("esp", data.online ? "Đã kết nối" : "Mất kết nối", data.online ? "ok" : "error");
  write("belt", { RUNNING: "Đang chạy", STOPPED: "Đã dừng" }[data.belt] || "Chưa rõ");
  write("scan", data.observing ? "Đang quét" : "Đang nghỉ");
  $("hint").hidden = data.observing;
  write("watchEsp", $("esp").textContent, $("esp").className);
  write("watchBelt", $("belt").textContent);
  if (!canReadLine()) write("watchMode", $("scan").textContent);
  const last = data.recent[0];
  write("watchLatest", last ? (last.code || "Kiện #" + last.number) + " · " + zones[last.zone] : "Chưa có",
    last?.zone === "ERROR" ? "error" : "");
  $("storage").hidden = !data.storage_error;
  write("period", data.observing ? "Lượt quét phiên này" : "Lượt quét phiên gần nhất");
  $("total").textContent = Object.values(data.counts).reduce((sum, value) => sum + value, 0);
  for (const button of buttons) button.querySelector("b").textContent = data.counts[button.dataset.zone];
  const stats = data.totals;
  write("success", String(stats.completed), "ok");
  write("running", String(stats.pending));
  write("missed", String(stats.attempts - stats.completed - stats.pending));
  $("unlinked").textContent = "Toàn bộ lịch sử · " + stats.unlinked + " lần thành công chưa ghép được mã kiện.";
  const newErrors = stats.errors !== lastErrors || stats.latest_error?.id !== latestError;
  latestError = stats.latest_error?.id;
  lastErrors = stats.errors;
  if (newErrors) {
    write("badge", String(lastErrors));
    const reason = reasons[stats.latest_error?.reason] || reasons[stats.latest_error?.detect_method];
    $("alert").textContent = (reason ? reason + " · " : "") + lastErrors + " kiện chờ kiểm tra →";
  }
  $("alert").hidden = !lastErrors || page === "error";
  if ($("report").hidden || JSON.stringify(recent) !== JSON.stringify(data.recent)) {
    recent = data.recent;
    showList();
  }
  if (changed) navigate("home");
  else if ($("report").hidden && page !== "home") navigate(page, true);
  else if (newErrors && page === "error" && !$("history").hidden) loadHistory();
  $("report").hidden = false;
  write("connection", "Cập nhật lúc " + clock.format(new Date()));
}

async function refresh() {
  if (document.hidden || poll || !$("login").hidden) return;
  clearTimeout(timer);
  const controller = poll = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 4500);
  $("refresh").disabled = true;
  try {
    const data = await request("status", { signal: controller.signal });
    if (poll === controller) render(data);
  } catch (error) {
    if (poll !== controller) return;
    if (error.status === 401) return signOut(user ? error.message : "");
    app?.pause();
    stopWatch();
    $("report").hidden = true;
    stopCamera();
    write("connection", "Mất kết nối với trạm. Đang thử lại…", "error");
  } finally {
    clearTimeout(timeout);
    if (poll === controller) {
      poll = null;
      $("refresh").disabled = false;
      timer = setTimeout(refresh, $("report").hidden ? 5000 : 2000);
    }
  }
}

$("refresh").onclick = refresh;
document.addEventListener("visibilitychange", () => document.hidden ? suspend() : refresh());
window.addEventListener("pagehide", suspend);
window.addEventListener("pageshow", refresh);
window.addEventListener("offline", () => {
  suspend();
  write("connection", "Mất mạng. Chờ kết nối lại…", "error");
});
window.addEventListener("online", refresh);
if (app) app.attach({ signOut, refresh, suspend, navigate });
refresh();
