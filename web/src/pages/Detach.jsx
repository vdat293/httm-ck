import { useLayoutEffect } from "react";
import { setupDetach } from "../controllers/Detach.js";
import "./Detach.css";

export default function Detach() {
  useLayoutEffect(() => { setupDetach(); }, []);
  return (
    <>
      <header>
        <div className="page-tools">
          <h1>Gán mã cho bưu kiện</h1>
          <div className="row">
            <span id="camBadge" className="badge">Đang kết nối camera…</span>
            <span id="modelBadge" className="badge">YOLO-OBB: …</span>
          </div>
        </div>
      </header>

      <main className="container">
        <DetectorControls />

        <ParcelCounts />

        <ParcelMonitor />
      </main>
    </>
  );
}

function DetectorControls() {
  return (
    <section className="toolbar" aria-label="Điều khiển tách vật thể và gán mã">
      <div className="row">
        <label>
          <strong>Camera</strong>
          <select defaultValue="0" id="slotSelect">
            <option value="0">Camera 1</option>
            <option value="1">Camera 2</option>
          </select>
        </label>
        <label>
          <strong>Bộ tách vật</strong>
          <select defaultValue="hybrid" id="detectorSelect">
            <option value="hybrid">Hybrid (YOLO-OBB + Nền)</option>
            <option value="yolo">YOLO11n-OBB (2 Cam USB)</option>
            <option value="background">Tách nền chống bóng</option>
          </select>
        </label>
        <label>
          <strong>Khóa sau</strong>
          <select defaultValue="2" id="confirmSelect">
            <option value="1">1 lần đọc đúng</option>
            <option value="2">2 lần đọc khớp</option>
            <option value="3">3 lần đọc khớp</option>
          </select>
        </label>
        <label>
          <strong>Tối đa</strong>
          <select defaultValue="5" id="attemptsSelect">
            <option value="3">3 lượt thử</option>
            <option value="5">5 lượt thử</option>
            <option value="8">8 lượt thử</option>
          </select>
        </label>
        <label><input id="trackerToggle" type="checkbox" defaultChecked /> Khóa sau khi gán</label>
      </div>
      <div className="row">
        <button id="liveBtn" className="active" aria-pressed="true">Tạm dừng phân tích</button>
        <button id="snapBtn" className="primary">Chụp và phân tích</button>
        <button id="resetBtn">Đặt lại theo dõi</button>
        <button id="copyJsonBtn">Sao chép JSON</button>
        <a href="/console#cameraTest">Chọn nguồn camera</a>
      </div>
    </section>
  );
}

function ParcelCounts() {
  return (
    <section className="kpi-grid" aria-label="Tổng hợp vật thể">
      <div className="kpi"><small>Tổng vật thể</small><strong id="kpiTotal">0</strong></div>
      <div className="kpi"><small>Đã khóa mã</small><strong id="kpiLocked">0</strong></div>
      <div className="kpi k-bac"><small>Miền Bắc</small><strong id="kpiBac">0</strong></div>
      <div className="kpi k-trung"><small>Miền Trung</small><strong id="kpiTrung">0</strong></div>
      <div className="kpi k-nam"><small>Miền Nam</small><strong id="kpiNam">0</strong></div>
      <div className="kpi k-err"><small>Hàng lỗi</small><strong id="kpiErr">0</strong></div>
      <div className="kpi"><small>Tìm vật / Đọc mã</small><strong id="kpiMs">—</strong></div>
    </section>
  );
}

function ParcelMonitor() {
  return (
    <section className="workspace">
      <div className="card">
        <div className="card-head">
          <h2>Camera băng chuyền</h2>
          <span id="streamModeBadge" className="badge cyan">Trực tiếp</span>
        </div>
        <div className="stage-wrap" id="stageWrap">
          <img id="videoImg" src="/api/cam/0/stream" alt="Luồng camera băng chuyền" />
          <canvas id="overlayCanvas"></canvas>
        </div>
        <ul className="legend">
          <li><span className="sw" style={{ color: "#60a5fa" }}></span> OBB BAC</li>
          <li><span className="sw" style={{ color: "#ffd270" }}></span> OBB TRUNG</li>
          <li><span className="sw" style={{ color: "#5ee9ad" }}></span> OBB NAM</li>
          <li><span className="sw" style={{ color: "#ff8e96" }}></span> OBB ERROR</li>
          <li><span className="sw" style={{ color: "#22d3ee" }}></span> Vùng QR / Mã vạch gắn với vật</li>
          <li><span className="sw dot" style={{ color: "#f472b6" }}></span> Tâm nắp sáng</li>
        </ul>
        <p id="statusLine" className="status-line" role="status">Đang chờ khung hình từ camera…</p>
      </div>

      <div className="card">
        <div className="card-head">
          <h2>Kết quả gán mã</h2>
          <span id="selectedBadge" className="badge">Chưa chọn vật</span>
        </div>
        <ul id="objectList" className="obj-list" aria-live="polite">
          <li className="empty-state">Đặt bưu kiện có mã QR hoặc mã vạch lên băng chuyền để tách vật và gán thông tin.</li>
        </ul>

        <div id="unmatchedWrap" hidden>
          <h3 style={{ fontSize: ".95rem", marginBottom: ".45rem", color: "var(--amber)" }}>Mã đọc được ngoài vật thể</h3>
          <ul id="unmatchedList" className="obj-list"></ul>
        </div>

        <details className="box">
          <summary>Xem dữ liệu JSON</summary>
          <pre id="jsonPreview" className="json-view">{'{}'}</pre>
        </details>
      </div>
    </section>
  );
}
