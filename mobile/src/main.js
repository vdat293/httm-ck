import { CapacitorHttp } from "@capacitor/core";
import { App } from "@capacitor/app";
import { Browser } from "@capacitor/browser";
import { LocalNotifications } from "@capacitor/local-notifications";
import { stationOrigin, stationTransport } from "./transport.js";
import { setupScanner } from "./qr.js";
import { setupControl } from "./control.js";

const $ = id => document.getElementById(id);
let base, connection, monitor, previous, authorized = false, loaded = false;
function theme(value) {
  document.documentElement.dataset.theme = value;
  $("theme").textContent = value === "dark" ? "Chế độ sáng" : "Chế độ tối";
}
theme(localStorage.theme || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"));
$("theme").onclick = () => {
  localStorage.theme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  theme(localStorage.theme);
};

function note(text, style = "error") {
  $("pairResult").textContent = text;
  $("pairResult").className = style;
  if (text && style === "error") $("pairResult").scrollIntoView({ block: "nearest" });
}
const stopScan = setupScanner(value => {
  $("stationUrl").value = "";
  try {
    $("stationUrl").value = stationOrigin(value);
    note("Đã đọc địa chỉ. Kiểm tra rồi bấm Kết nối.", "ok");
    $("pairForm").scrollIntoView({ block: "nearest" });
  } catch (error) { note(error.message); }
}, note);

const client = {
  request: (...args) => connection.request(...args),
  image: path => connection.image(path),
  attach: callbacks => { monitor = callbacks; },
  pause() {
    closeControl();
    $("lost").hidden = !authorized || document.hidden;
  },
  signedOut() {
    connection.clear();
    authorized = false;
    previous = null;
    $("lost").hidden = true;
    $("stationName").disabled = false;
    $("stationName").textContent = "Đổi trạm · " + new URL(base).host;
    $("alertState").textContent = "";
  },
  update(data) {
    authorized = true;
    const total = Object.values(data.counts).reduce((sum, value) => sum + value, 0);
    for (const tile of document.querySelectorAll(".zones [data-zone]")) {
      const count = data.counts[tile.dataset.zone] || 0;
      tile.style.setProperty("--share", (total ? count / total * 100 : 0) + "%");
    }
    $("lost").hidden = true;
    $("stationName").textContent = new URL(base).host;
    $("stationName").disabled = true;
    $("consoleLink").hidden = data.user.role !== "admin";
    $("pickOptions").hidden = data.user.role !== "admin";
    const latest = data.totals.latest_error?.id;
    if (previous && localStorage.alerts === "yes") {
      if (previous.online && !data.online) notify(21, "Mất kết nối ESP32", "Kiểm tra thiết bị tại trạm.");
      if (latest && latest !== previous.latest && data.totals.errors >= previous.errors) {
        notify(22, "Có kiện cần kiểm tra", data.totals.errors + " kiện đang chờ xử lý.");
      }
    }
    previous = { online: data.online, latest, errors: data.totals.errors };
  },
};

const closeControl = setupControl(client, async () => {
  try { await Browser.open({ url: base + "/console" }); }
  catch { $("commandResult").textContent = "Mở " + base + "/console trong trình duyệt rồi đăng nhập lại."; }
});

function alertLabel() {
  $("alerts").textContent = localStorage.alerts === "yes" ? "Tắt thông báo" : "Bật thông báo";
}
alertLabel();
$("alerts").onclick = async () => {
  try {
    if (localStorage.alerts === "yes") localStorage.alerts = "no";
    else {
      const permission = await LocalNotifications.requestPermissions();
      if (permission.display !== "granted") throw Error();
      localStorage.alerts = "yes";
    }
    alertLabel();
    $("alertState").textContent = localStorage.alerts === "yes" ?
      "Cảnh báo hàng lỗi và mất ESP32 khi ứng dụng đang theo dõi trạm." : "Đã tắt thông báo.";
  } catch { $("alertState").textContent = "Cho phép thông báo trong cài đặt của điện thoại."; }
};
async function notify(id, title, body) {
  try { await LocalNotifications.schedule({ notifications: [{ id, title, body, foreground: true }] }); }
  catch { $("alertState").textContent = "Thiết bị chưa nhận được thông báo."; }
}

async function connect(input) {
  stopScan();
  $("connect").disabled = true;
  $("pairScan").disabled = true;
  $("qrFile").disabled = true;
  $("stationUrl").readOnly = true;
  note("Đang kiểm tra máy trạm…", "muted");
  try {
    const origin = stationOrigin(input);
    const candidate = stationTransport(origin, CapacitorHttp);
    const info = await candidate.request("/mobile/station");
    if (info?.service !== "httm-station" || info.version !== 1) throw Error("Sai dịch vụ hoặc trạm chưa được cập nhật.");
    base = localStorage.station = origin;
    connection = candidate;
    if (!loaded) {
      globalThis.stationClient = client;
      await import("../public/monitor.js");
      loaded = true;
    }
    $("pairing").hidden = true;
    $("session").hidden = false;
    $("appScreen").hidden = false;
    monitor.signOut();
    $("username").value = "";
    note("");
  } catch (error) { note(error.message); }
  finally {
    $("pairScan").disabled = $("connect").disabled = $("qrFile").disabled = $("stationUrl").readOnly = false;
  }
}

$("pairForm").onsubmit = event => { event.preventDefault(); connect($("stationUrl").value); };
$("stationName").onclick = () => {
  if (authorized || !$("pairing").hidden) return;
  monitor.signOut();
  localStorage.removeItem("station");
  $("stationName").disabled = true;
  $("stationName").textContent = "Chưa kết nối";
  $("pairing").hidden = false;
  $("session").hidden = $("appScreen").hidden = true;
  $("stationUrl").value = "";
};
$("offlineExit").onclick = () => {
  if (confirm("Thoát trên thiết bị này? Phiên trên máy trạm sẽ tự hết hạn.")) monitor.signOut();
};
document.addEventListener("visibilitychange", () => { if (document.hidden) stopScan(); });
App.addListener("appStateChange", ({ isActive }) => {
  if (!isActive) { stopScan(); monitor?.suspend(); }
  else monitor?.refresh();
});
App.addListener("backButton", () => {
  if (!$("scanner").hidden) stopScan();
  else if (!$("operations").hidden) closeControl();
  else if ($("watchStage").classList.contains("full")) $("watchZoom").click();
  else if (!$("accountPanel").hidden) $("accountToggle").click();
  else if (authorized && !$("detail").hidden) $("back").click();
  else if (authorized && $("live").hidden) monitor.navigate("home");
  else App.minimizeApp();
});
if (localStorage.station) {
  $("stationUrl").value = localStorage.station;
  connect(localStorage.station);
}
