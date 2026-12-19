import { useLayoutEffect } from "react";
import { setupTrainArm } from "../controllers/TrainArm.js";
import "./TrainArm.css";

export default function TrainArm() {
  useLayoutEffect(() => { setupTrainArm(); }, []);
  return (
    <>
      <header>
        <div className="page-tools">
          <h1>Hiệu chỉnh tay gắp</h1>
          <div className="row">
            <span id="uart" className="dim">Đang kết nối</span>
            <button id="toggle" className="primary" disabled>Chạy tự động</button>
            <button id="stop">Dừng khẩn cấp</button>
          </div>
        </div>
      </header>
      <main>
        <div className="bar intro">
          <div className="row">
            <span className="dim">Trụ tím · Bộ Mặc định · Điểm thả chung</span>
            <a href="#saved">Điểm đã lưu</a>
            <a href="#attempts">Lịch sử và đánh giá</a>
          </div>
          <label className="row"
            ><select id="camera" aria-label="Camera gắp">
              <option value="0">Camera 1</option>
              <option value="1">Camera 2</option></select
            ><span id="belt" className="dim"></span
          ></label>
        </div>
        <div id="feedback" role="alert"></div>
        <div id="notice" role="status">Đang kiểm tra vùng gắp…</div>
        <div id="reviewBar" className="bar pad" hidden>
          <span id="reviewBarText">Đánh giá lần gắp để chạy tiếp</span>
          <div className="row">
            <button id="barGood" type="button" className="primary">Đạt, lưu mẫu và chạy tiếp</button>
            <button id="barTune" type="button">Còn lệch, hiệu chỉnh và chạy tiếp</button>
          </div>
        </div>
        <div className="grid">
          <CameraView />
          <div className="stack">
            <TrainingStats />
            <Setup />
            <ReviewTools />
          </div>
        </div>
        <div className="grid bottom">
          <SavedPoints />
          <Attempts />
        </div>
      </main>
      <dialog id="reviewDialog">
        <div className="bar pad">
          <h2 id="dlgTitle">Đánh giá lần gắp</h2>
          <button id="dlgClose" className="btn-sm" type="button">Đóng</button>
        </div>
        <div className="dlg-body">
          <div id="dlgPhotoWrap" hidden>
            <div className="row" id="dlgPhotoTabs" style={{ marginBottom: "8px" }}></div>
            <img id="dlgPhoto" className="dlg-photo" alt="Ảnh xác nhận lần gắp" />
          </div>
          <p id="dlgMeta" className="mono dim" style={{ whiteSpace: "pre-line", fontSize: "13.5px" }}></p>
          <div className="row" id="dlgRatings">
            <button type="button" data-rating="good" className="btn-sm">✓ Đạt chuẩn</button>
            <button type="button" data-rating="needs_tune" className="btn-sm">↻ Chưa đủ tốt (±1–2°)</button>
            <button type="button" data-rating="bad" className="btn-sm">✕ Không đạt</button>
            <button type="button" data-rating="" className="btn-sm">Xóa đánh giá</button>
          </div>
          <div id="dlgDeltaBox">
            <small className="dim" style={{ display: "block", marginBottom: "6px" }}>Hướng tinh chỉnh góc cho lần sau (để tất cả 0° nếu muốn hệ thống tự dò ±1–2°):</small>
            <div className="delta-grid">
              <label>S0 (Đế)<select defaultValue="0" id="d0"><option value="-2">-2°</option><option value="-1">-1°</option><option value="0">0°</option><option value="1">+1°</option><option value="2">+2°</option></select></label>
              <label>S1 (Vai)<select defaultValue="0" id="d1"><option value="-2">-2°</option><option value="-1">-1°</option><option value="0">0°</option><option value="1">+1°</option><option value="2">+2°</option></select></label>
              <label>S2 (Khuỷu)<select defaultValue="0" id="d2"><option value="-2">-2°</option><option value="-1">-1°</option><option value="0">0°</option><option value="1">+1°</option><option value="2">+2°</option></select></label>
              <label>S3 (Cổ tay)<select defaultValue="0" id="d3"><option value="-2">-2°</option><option value="-1">-1°</option><option value="0">0°</option><option value="1">+1°</option><option value="2">+2°</option></select></label>
            </div>
          </div>
          <label style={{ display: "grid", gap: "4px", fontSize: "13px", color: "var(--dim)" }}>Ghi chú thực tế
            <input id="reviewNote" type="text" maxLength="240" placeholder="Ví dụ: hơi lệch phải, chạm mép nắp, kẹp đẹp..." />
          </label>
          <div className="bar">
            <small id="dlgPreview" className="ok"></small>
            <button id="dlgSave" type="button">Lưu đánh giá</button>
          </div>
        </div>
      </dialog>
    </>
  );
}

function CameraView() {
  return (
    <section>
      <div className="bar pad">
        <h2>Vùng gắp</h2>
        <div className="row">
          <span id="point" className="mono">Chờ tâm vật</span><button id="reset" hidden>Theo tâm vật</button>
        </div>
      </div>
      <div id="stage">
        <img id="image" alt="Băng chuyền" /><canvas
          width="640"
          height="480"
          id="map"
          aria-label="Nhấp vào vùng đã dạy để xem góc"
        ></canvas>
        <div id="offline">Đang chờ ảnh…</div>
      </div>
      <div className="pad">
        <div className="row">
          <span className="ok">△ Nội suy</span><span style={{ color: "#7040a4" }}>┄ Vùng ước tính</span><span style={{ color: "var(--blue)" }}>● Đã dạy</span
          ><span className="warn">◆ Tự học</span>
        </div>
        <p className="dim" id="alignment"></p>
        <p className="dim" id="guide">Bấm vào ảnh để xem góc. Điểm xem thử không điều khiển tay.</p>
        <a id="outside" hidden href="/teach">Dạy thêm mẫu tại vị trí ngoài vùng →</a>
      </div>
    </section>
  );
}

function TrainingStats() {
  return (
    <section className="pad stats">
      <div><b id="total">—</b><small>Điểm gắp</small></div>
      <div><b id="learned" className="ok">—</b><small>Điểm tự học</small></div>
      <div><b id="cells">—</b><small>Tam giác</small></div>
    </section>
  );
}

function Setup() {
  return (
    <section className="pad">
      <div className="bar">
        <h2 id="title">Góc dự kiến</h2>
        <span className="dim">Đơn vị °</span>
      </div>
      <div className="scroll">
        <table>
          <thead>
            <tr>
              <th>Góc</th>
              <th>S0</th>
              <th>S1</th>
              <th>S2</th>
              <th>S3</th>
              <th>S4</th>
              <th>S5</th>
            </tr>
          </thead>
          <tbody id="angles"></tbody>
        </table>
      </div>
      <p className="dim" id="method">Chờ dữ liệu nội suy.</p>
    </section>
  );
}

function ReviewTools() {
  return (
    <section className="pad">
      <div className="bar">
        <h2>Kiểm tra lần gắp</h2>
        <span className="ok" id="phase"></span>
      </div>
      <ul id="checks">
        <li data-key="grip">ESP32 xác nhận góc gắp</li>
        <li data-key="lift">Camera thấy trụ được nâng</li>
        <li data-key="clear">Băng trống và IR thông</li>
        <li data-key="release">ESP32 xác nhận góc mở tại điểm thả</li>
        <li data-key="home">Tay về HOME</li>
      </ul>
      <p id="decision" className="dim">Chỉ lưu bộ góc mới khi đủ các xác nhận và ESP32 báo hoàn tất.</p>
      <small>Chế độ tự động chạy liên tục và điều khiển máy thật. Mọi lượt đều có nhật ký. Lượt bị dừng không dùng để học.</small>
    </section>
  );
}

function SavedPoints() {
  return (
    <section id="saved">
      <div className="bar pad">
        <h2>Điểm đã lưu</h2>
        <a href="/teach">Quản lý mẫu →</a>
      </div>
      <div className="scroll">
        <table>
          <thead>
            <tr>
              <th>Ảnh</th>
              <th>Tâm (px)</th>
              <th>Gắp S0–S5</th>
              <th>Nâng S0–S5</th>
              <th>Nguồn</th>
            </tr>
          </thead>
          <tbody id="points"></tbody>
        </table>
      </div>
    </section>
  );
}

function Attempts() {
  return (
    <section id="attempts">
      <div className="bar pad">
        <h2>Lịch sử gắp &amp; Đánh giá</h2>
        <small id="session"></small>
      </div>
      <div className="pad">
        <small id="counts">Đang đọc lịch sử…</small>
        <div id="reviewCounts" className="dim" style={{ fontSize: "13px", marginTop: "4px" }}></div>
        <p className="dim" style={{ marginTop: "6px" }}>Mỗi lượt lưu điểm, góc gắp/nâng, ảnh xác nhận và kết quả. Đánh giá <b>Chưa đủ tốt</b> để lần gắp sau tự tinh chỉnh 1–2° ở các góc nội suy.</p>
        <div className="report-bar">
          <div className="row"><button id="latest" className="btn-sm" hidden>Mới nhất</button><button id="older" className="btn-sm" hidden>Cũ hơn</button></div>
          <button id="exportReport" className="btn-sm">Lưu &amp; xuất gói báo cáo (.json)</button>
        </div>
        <small id="reportStatus" className="dim" style={{ display: "block", marginTop: "6px" }}></small>
      </div>
      <ul id="history"></ul>
    </section>
  );
}
