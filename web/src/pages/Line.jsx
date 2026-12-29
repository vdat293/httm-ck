import { useEffect, useState, useRef } from "react";
import { api } from "../controllers/lineApi.js";
import { useCameraOverlay } from "../controllers/useCameraOverlay.js";
import { drawBoxes } from "../controllers/drawBoxes.js";
import { useLine } from "../controllers/useLine.js";
import { Advisor, DifficultAngle } from "./LineAdvisor.jsx";
import "./Line.css";

const names = {
  READY: "ESP32 sẵn sàng",
  "SORT:READY": "Đã bật chế độ tự động. Chờ kiện mới.",
  "SORT:HELD_IR": "IR phát hiện vật. ESP32 đã dừng băng.",
  "SORT:HELD_CAMERA": "Đã dừng băng để xác định vị trí.",
  "LOG:EMERGENCY_STOP": "ESP32 xác nhận dừng.",
};
const zoneNames = { BAC: "Miền Bắc", TRUNG: "Miền Trung", NAM: "Miền Nam", ERROR: "Cần kiểm tra" };
const methodNames = {
  edge_taught: "Mẫu đã dạy tại mép băng",
  visual_corrected: "Đã chỉnh đế sau khi đo kẹp mở",
  human_approved: "Góc đã duyệt chuẩn",
  rl_policy: "Hiệu chỉnh theo mô hình học tăng cường",
  review_tuned: "Tự chỉnh ±1–2° sau đánh giá",
  miss_tuned: "Tự chỉnh ±1–2° sau gắp hụt",
  verified_history: "Ưu tiên lịch sử thành công",
  affine: "Ước tính ngoài lưới",
  delaunay: "Nội suy tam giác",
  segment: "Nội suy đoạn nối",
  nearest_snap: "Điểm chuẩn gần nhất",
};
function formatDelta(delta) {
  if (!Array.isArray(delta)) return "";
  return delta.map((v, i) => (v ? `S${i} ${v > 0 ? "+" : ""}${v}°` : "")).filter(Boolean).join(", ");
}
function isError(event) {
  return event.dir === "ERR" || event.msg.startsWith("ERROR:");
}
function eventText(e) {
  return names[e.msg] ||
      (e.msg.startsWith("SORT:OPEN:") && (e.msg.endsWith(":1") ? "Đang đo lại sau khi chỉnh đế." : "Đã hạ tay. Đang đo khi kẹp mở.")) ||
      (e.msg.startsWith("Connected to ")
        ? "Đã nối ESP32"
        : e.msg.startsWith("Disconnected from ")
          ? "Ngắt kết nối ESP32"
          : e.msg);
}
function setupLink(d, cam, reason) {
  if (!cam?.active) return ["Chọn nguồn camera", "/console#cameraTest"];
  if (d.testing) return ["Xem lần chạy thử", "/console#pickTestConsole"];
  if (!d.online) return ["Kết nối ESP32", "/console#uartTest"];
  if (d.belt !== "STOPPED" || reason.includes("IR")) return ["Kiểm tra băng chuyền và IR", "/console#beltTest"];
  if (reason.includes("kẹp mở")) return ["Xem điểm gắp", "/teach"];
  return ["Thiết lập gắp thả", "/console#sampleTest"];
}
function blockedReason(d, cam, config) {
  if (!d) return "Mất kết nối máy chủ.";
  if (!cam?.active) return "Camera chưa có ảnh.";
  if (d.testing) return "Đang chạy thử tay.";
  if (!d.online) return "ESP32 chưa kết nối.";
  if (d.belt !== "STOPPED") return "Dừng băng chuyền trước khi chạy tự động.";
  return config?.ready ? "" : config?.message || "Đang kiểm tra cấu hình…";
}
function stateText(d, active, awaiting, reason) {
  if (!d) return "Mất kết nối";
  if (awaiting) return "Chờ đánh giá lần gắp";
  if (!active) return reason ? "Chưa sẵn sàng" : "Sẵn sàng";
  return {
    locating: "Đang xác định vị trí gắp",
    picking: "Đang gắp và kiểm tra",
    waiting: "Chờ kiện tiếp theo",
  }[d.pick_state] || "Đang chạy tự động";
}

function Camera({ data, slot, cam, disabled, onChange, message, anchors }) {
  const canvas = useRef(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!failed) return;
    const timer = setTimeout(() => setFailed(false), 1500);
    return () => clearTimeout(timer);
  }, [failed]);
  const live = cam?.active && !failed;
  const overlay = useCameraOverlay(slot, cam?.uid, !!live && !anchors);
  useEffect(() => { drawBoxes(canvas.current, data, slot, anchors, overlay); }, [data, slot, anchors, overlay]);
  return (
    <section>
      <div className="panelHead">
        <div className="row">
          <select id="camera" aria-label="Chọn camera" value={slot} disabled={disabled}
            onChange={event => onChange(Number(event.target.value))}>
            <option value="0">Camera 1</option><option value="1">Camera 2</option>
          </select>
          <span id="camState" className={live ? "status ok" : "status warn"}>{live ? "Trực tiếp" : "Mất hình"}</span>
        </div>
        <small id="fps">{live && Math.round(cam.fps) + " FPS"}</small>
      </div>
      <div id="feed">
        <div id="screen" hidden={!live}>
          <img id="stream" alt="Camera băng chuyền" src={live ? "/api/cam/" + slot + "/stream" : undefined}
            onError={() => setFailed(true)} />
          <canvas ref={canvas} id="overlay" />
        </div>
        <span id="offline" hidden={!!live}>Chưa có hình ảnh</span>
      </div>
      <div className="row foot">
        <span id="message">{message}</span>
        <span id="rpm">{data?.online && data.belt === "RUNNING" && data.rpm.toFixed(1) + " RPM"}</span>
      </div>
    </section>
  );
}

function Shipment({ parcel }) {
  const { recipient_name, address, province } = parcel?.shipment || {};
  const location = [address, province].filter(Boolean).join(", ");
  return (
    <div id="shipment" aria-live="polite">
      {parcel ? <>
        <strong>{[parcel.tracking_code, zoneNames[parcel.zone] || "Cần kiểm tra"].filter(Boolean).join(" · ")}</strong>
        {recipient_name && <p>{recipient_name}</p>}
        {location && <p>{location}</p>}
      </> : "Chưa có mã"}
    </div>
  );
}

function Journal({ data, parcel }) {
  const [filter, setFilter] = useState("all");
  const events = (data?.events || []).filter((event, i, all) => {
    if (event.msg === "SORT:DONE") return false;
    if (filter === "parcel" && !event.msg.startsWith("#")) return false;
    if (filter === "error" && !isError(event)) return false;
    const previous = all[i - 1];
    return !previous || previous.msg !== event.msg || event.epoch - previous.epoch > 1;
  }).reverse();
  return (
    <aside>
      <div className="panelHead">
        <h2>Kiện vừa quét</h2>
        <span id="counter">{data ? data.scan_count + " mã · " + data.pick_count + " chu trình" : "—"}</span>
      </div>
      <Shipment parcel={parcel} />
      <div className="panelHead">
        <h2>Nhật ký hoạt động</h2>
        <select id="eventFilter" aria-label="Lọc nhật ký" value={filter} onChange={e => setFilter(e.target.value)}>
          <option value="all">Tất cả</option><option value="parcel">Bưu kiện</option><option value="error">Lỗi</option>
        </select>
      </div>
      <ol id="events" aria-label="Nhật ký mới nhất">
        {events.map((e, i) => (
          <li key={e.epoch + "-" + i}>
            <time>{e.ts}</time>
            <span className={e.msg.startsWith("#") ? "parcel" : isError(e) ? "error" : e.dir === "AUTO" ? "ok" : ""}>
              {eventText(e)}
            </span>
          </li>
        ))}
        {!events.length && <li className="empty">{filter === "all" ? "Chưa có sự kiện." : "Không có sự kiện phù hợp."}</li>}
      </ol>
    </aside>
  );
}

function Review({ review, busy, onRate, admin }) {
  const [alignment, setAlignment] = useState("");
  const [delta, setDelta] = useState([0, 0, 0, 0]);
  const [note, setNote] = useState("");
  const hasPhoto = review?.photo_stage === "preclose" && review.photos.includes("confirm");
  const base = review && "train-tay/history/" + encodeURIComponent(review.attempt_id);
  useEffect(() => {
    if (!hasPhoto) return;
    let closed = false;
    api(base + "/alignment").then(result => {
      if (!closed) setAlignment(result.message);
    }).catch(() => {});
    return () => { closed = true; };
  }, [base, hasPhoto]);
  if (!review) return <div id="reviewGate" hidden />;
  const photo = "/api/" + base + "/image?kind=confirm";
  const adjustment = formatDelta(review.adjustment);
  const method = [methodNames[review.method] || review.method, adjustment].filter(Boolean).join(" · ");
  const info = [
    alignment, ...(review.visual_checks || []).map(check => check.reason),
    hasPhoto ? "Ảnh khi tay đã hạ, ngay trước khi đóng kẹp." : "Không có ảnh đúng thời điểm trước khi đóng kẹp.",
    "Gắp " + review.pose.join("° ") + "°  |  Nâng " + review.above_pose.join("° ") + "°",
    review.base_pose && adjustment && "Nội suy gốc " + review.base_pose.join("° ") + "° · Hiệu chỉnh " + adjustment,
    "Nếu kẹp còn lệch, hệ thống tự chỉnh ±1–2° khi chưa nhập góc chỉnh.",
  ].filter(Boolean);
  return (
    <div id="reviewGate" className={hasPhoto ? "" : "no-photo"}>
      {hasPhoto && <a id="reviewPhotoLink" href={photo} target="_blank" rel="noopener">
        <img id="reviewPhoto" src={photo} alt="Tay đã hạ, trước khi đóng kẹp" />
      </a>}
      <div>
        <div className="reviewHead">
          <h2>Đánh giá lần gắp</h2>
          <span id="reviewZone" className="reviewMeta">{zoneNames[review.zone] || review.zone} · ({review.center.join(", ")} px)</span>
          <span id="reviewMethod" className="reviewMeta" hidden={!method}>{method}</span>
        </div>
        <p id="reviewInfo">{info.join("\n")}</p>
        <div className="reviewBtns">
          <button id="rateGood" disabled={busy} onClick={() => onRate("good", null, note)}>Đạt, lưu mẫu và chạy tiếp</button>
          <button id="rateTune" disabled={busy} onClick={() => onRate("needs_tune", delta.some(Boolean) ? delta : null, note)}>
            Còn lệch, hiệu chỉnh và chạy tiếp
          </button>
        </div>
        <details id="reviewExtras">
          <summary>{admin ? "Chỉnh góc servo và thêm ghi chú" : "Thêm ghi chú"}</summary>
          {admin && <div className="deltaRow">
            {["Đế", "Vai", "Khuỷu", "Cổ tay"].map((name, index) => (
              <label key={name}>S{index} ({name})
                <select id={"rd" + index} value={delta[index]}
                  onChange={event => setDelta(delta.map((n, i) => i === index ? Number(event.target.value) : n))}>
                  {[-2, -1, 0, 1, 2].map(n => <option key={n} value={n}>{n > 0 && "+"}{n}°</option>)}
                </select>
              </label>
            ))}
          </div>}
          <input id="reviewNote" maxLength={240} aria-label="Ghi chú lần gắp" placeholder="Ví dụ kẹp lệch sang phải"
            value={note} onChange={event => setNote(event.target.value)} />
        </details>
      </div>
    </div>
  );
}

async function downloadProfile(slot) {
  const { profile } = await api("train-tay/report-profile/save?slot=" + slot, "POST");
  const url = URL.createObjectURL(new Blob([JSON.stringify(profile, null, 2)], { type: "application/json" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = "report_profile.json";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  const summary = profile.summary;
  return "Đã xuất cấu hình báo cáo (" + summary.approved_points + "/" + summary.total_points
    + " điểm chuẩn, " + (summary.reviews.good || 0) + " lượt đạt). " + (summary.warnings || []).join(" ");
}

export default function Line({ admin }) {
  const { data, cam, config, scanError, slot, setCamera, refresh, mode, setMode, liftQr, setLift, continuous, setContinuous, query } = useLine(admin);
  const [advisor, setAdvisor] = useState(false);
  const [anchors, setAnchors] = useState(null);
  const localAdmin = admin && ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
  const canAnalyze = localAdmin && data?.online && cam?.active && !data.mode && !data.testing && data.belt === "STOPPED";
  const [pending, setPending] = useState("");
  const [error, setError] = useState("");
  const [feedback, setFeedback] = useState("");
  const [stopMessage, setStopMessage] = useState("");
  const active = !!data?.mode;
  const review = data?.pick_state === "awaiting_review" ? data.pending_review : null;
  const reason = data === undefined ? "Đang kiểm tra cấu hình…" : blockedReason(data, cam, config);
  const [link, target] = setupLink(data, cam, reason);
  const selected = cam?.active && data.observing && data.scan_slot === slot;
  const message = !data ? "Chờ trạng thái máy chủ…" : active ? data.message
    : data.fault || scanError || (cam?.active ? config?.description || "Camera tự động đọc mã QR." : "");

  async function run(action, operation) {
    if (pending) return;
    setPending(action);
    setError("");
    setFeedback("");
    try {
      setFeedback(await operation() || "");
    } catch (error) {
      setError(error.message);
    } finally {
      setPending("");
      refresh();
    }
  }

  function toggle() {
    setStopMessage("");
    run("toggle", async () => {
      if (active) await api("line/stop", "POST");
      else await api("line/start?" + query, "POST", undefined, localAdmin && mode === "box" && advisor);
    });
  }

  function rate(rating, delta, note) {
    run("review", async () => {
      const response = await api("line/review-continue", "POST", {
        attempt_id: review.attempt_id, rating, delta, note: note.trim(),
      });
      if (rating === "good") return "Đã lưu mẫu đạt và tiếp tục chạy tự động.";
      const next = response.next_prediction;
      return "Đã lưu đánh giá còn lệch và tiếp tục chạy tự động." +
        (next ? " Góc lần sau " + next.pose.join("° ") + "° · " + formatDelta(next.adjustment) : "");
    });
  }

  async function emergencyStop() {
    setStopMessage("Đang gửi lệnh dừng khẩn cấp…");
    try {
      await api("system/estop", "POST");
      setStopMessage("Đã gửi lệnh dừng khẩn cấp.");
    } catch {
      setStopMessage("Không xác nhận được lệnh dừng. Kiểm tra thiết bị ngay.");
    }
    refresh();
  }

  return (
    <main>
      <div className="pageHead">
        <h1>Giám sát băng chuyền</h1>
        <div className="row">
          <span id="online" className={data?.online ? "status ok" : "status warn"}>
            {data === undefined ? "Đang kiểm tra ESP32" : !data ? "Máy chủ ngoại tuyến" : data.online ? "ESP32 đã nối" : "ESP32 ngoại tuyến"}
          </span>
          <a href={admin ? "/console#beltTest" : undefined} id="beltStatus">
            {data?.online && data.belt === "RUNNING" ? "Băng đang chạy" : data?.online && data.belt === "STOPPED" ? "Băng đã dừng" : "Kiểm tra băng chuyền"}
          </a>
        </div>
      </div>
      <div className="controls">
        <div className="group">
          <button id="toggle" className={active ? "running" : ""} onClick={toggle}
            disabled={!!pending || !data || (!active && !!reason)}>
            <svg viewBox="0 0 20 20" aria-hidden="true"><path id="actionIcon" d={active ? "M3 3H17V17H3Z" : "M4 2 L18 10 4 18Z"} /></svg>
            <span id="action">{pending === "toggle" ? "Đang xử lý…" : active ? "Dừng tự động" : "Chạy tự động"}</span>
          </button>
          <button id="stop" onClick={emergencyStop}>
            <svg viewBox="0 0 20 20" aria-hidden="true"><rect x="2" y="2" width="16" height="16" rx="2" /></svg>
            Dừng khẩn cấp
          </button>
        </div>
        <span className={"status " + (review ? "warn" : active ? "ok" : reason ? "warn" : "")} id="state" role="status">
          {data === undefined ? "Đang tải" : stateText(data, active, review, reason)}
        </span>
        {admin && <button id="exportBtn" disabled={!!pending} onClick={() => run("export", () => downloadProfile(slot))}>Xuất báo cáo JSON</button>}
        <p id="estopMsg" role="alert">{stopMessage}</p>
      </div>
      <div className="lineOptions row">
        <label>Chế độ gắp
          <select id="pickMode" value={mode} disabled={!!pending || active || !admin || slot !== 0}
            onChange={event => { setMode(event.target.value); setError(""); }}>
            <option value="box">Hộp IR</option>
            <option value="pick">Theo cấu hình đã dạy</option>
          </select>
        </label>
        <label hidden={mode !== "box"}>Số lượt
          <select value={String(active ? data.continuous : continuous)} disabled={!!pending || active || !admin}
            onChange={event => setContinuous(event.target.value === "true")}>
            <option value="false">Một lượt</option>
            <option value="true">Liên tục</option>
          </select>
        </label>
        <label hidden={mode !== "box"}>Xử lý QR
          <select id="boxLiftQr" value={liftQr} disabled={!!pending || active || !admin}
            onChange={event => { setLift(event.target.value); setError(""); }}>
            <option value="off">Không đọc được QR, đưa thẳng vào ERR</option>
            <option value="fallback">Nâng đọc lại, nếu lỗi đưa vào ERR</option>
            <option value="verify">Đối chiếu QR sau khi nâng</option>
          </select>
        </label>
        {admin && slot !== 0 && <small>Chọn Camera 1 để dùng Hộp IR.</small>}
        {data?.qr_ms != null && <small>Đọc QR sau {data.qr_ms} ms</small>}
      </div>
      {localAdmin && <Advisor key={slot} slot={slot} enabled={canAnalyze} blocked={config?.ready === false || !!data?.fault}
        setAnchors={setAnchors} advisor={advisor} setAdvisor={setAdvisor} active={active} />}
      <DifficultAngle info={data?.difficult_angle} active={active} />
      <details className="manual">
        <summary>Vận hành thủ công</summary>
        <p>Quan sát trực tiếp vùng làm việc và dừng băng trước khi di chuyển tay gắp.</p>
        <div className="row">
          {[
            ["belt/stop", "Dừng băng"], ["arm/home", "Về HOME"],
            ["line/grip/open", "Mở kẹp"], ["line/grip/close", "Đóng kẹp"],
          ].map(([path, label]) => (
            <button key={path}
              disabled={!!pending || !data?.online || active || data.testing || (path !== "belt/stop" && data.belt !== "STOPPED")}
              onClick={() => {
                if (path !== "belt/stop" && !window.confirm(label + " ngay khi vùng làm việc đã trống?")) return;
                run(path, async () => {
                  await api(path, "POST");
                  return "Đã thực hiện lệnh " + label.toLowerCase() + ".";
                });
              }}>{label}</button>
          ))}
        </div>
      </details>
      <p id="reviewFeedback" role="status" hidden={!feedback}>{feedback}</p>
      <Review key={review?.attempt_id} review={review} busy={!!pending} onRate={rate} admin={admin} />
      <div id="notice" hidden={!error && (active || !reason || data === undefined)}>
        <span id="reason">{error || (data?.fault && data.fault !== reason ? data.fault + " " + reason : reason)}</span>
        {admin && <a href={target} id="setupLink" hidden={!data || !!error}>{link} →</a>}
      </div>
      <div className="layout">
        <Camera data={data} cam={cam} slot={slot} disabled={!!pending || active} message={message}
          anchors={canAnalyze && anchors?.slot === slot ? anchors.measurements : null}
          onChange={value => { setError(""); setCamera(value); }} />
        <Journal data={data} parcel={selected ? data.latest : null} />
      </div>
    </main>
  );
}
