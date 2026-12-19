import { useLayoutEffect } from "react";
import { setupCapture } from "../controllers/Capture.js";
import "./Capture.css";

export default function Capture() {
  useLayoutEffect(() => { setupCapture(); }, []);
  return (
    <>
      <header>
        <div className="page-tools">
          <h1>Thu thập ảnh huấn luyện</h1>
          <div className="row">
            <span id="camBadge" className="badge">Camera: …</span>
            <span id="beltBadge" className="badge">Băng chuyền: …</span>
            <button className="estop" id="captureStop">Dừng khẩn cấp</button>
          </div>
        </div>
      </header>

      <main className="container">
        <PhotoStats />

        <PhotoCapture />

        <Gallery />
      </main>

      <div id="lightbox" className="lightbox" hidden>
        <div className="lightbox-inner">
          <div className="card-head">
            <strong id="lbTitle">Xem ảnh</strong>
            <div className="row">
              <button id="lbDelete" className="danger">Xóa ảnh này</button>
              <button id="lbClose">Đóng [Esc]</button>
            </div>
          </div>
          <img id="lbImg" alt="Ảnh phóng to" />
        </div>
      </div>
    </>
  );
}

function PhotoStats() {
  return (
    <section className="kpi-grid" aria-label="Thống kê ảnh thu thập">
      <div className="kpi"><small>Tổng ảnh đã lưu</small><strong id="kpiTotal">0</strong></div>
      <div className="kpi k-empty"><small>Băng chuyền TRỐNG</small><strong id="kpiEmpty">0</strong></div>
      <div className="kpi k-obj"><small>Ảnh CÓ VẬT</small><strong id="kpiObject">0</strong></div>
      <div className="kpi"><small>Cam 1 (Trống / Vật)</small><strong id="kpiCam1">0 / 0</strong></div>
      <div className="kpi"><small>Cam 2 (Trống / Vật)</small><strong id="kpiCam2">0 / 0</strong></div>
    </section>
  );
}

function PhotoCapture() {
  return (
    <section className="workspace">
      <div className="card">
        <div className="card-head">
          <h2>Camera trực tiếp</h2>
          <div className="row">
            <select defaultValue="0" id="slotSelect" aria-label="Chọn camera đang chụp">
              <option value="0">Camera 1</option>
              <option value="1">Camera 2</option>
            </select>
            <button id="presetCam1" className="pill">Chỉ camera 1</button>
            <button id="presetCam2" className="pill">Chỉ camera 2</button>
            <button id="presetDual" className="pill">Cả hai camera</button>
          </div>
        </div>

        <div className="stage-wrap">
          <img id="liveImg" src="/api/cam/0/stream" alt="Luồng camera đang thu thập ảnh" />
          <div id="flashEl" className="flash-overlay"></div>
          <div id="toastEl" className="capture-toast" hidden></div>
        </div>

        <div className="row" style={{ justifyContent: "space-between" }}>
          <div className="row">
            <button id="beltStartBtn" disabled>Chạy băng chuyền</button>
            <button id="beltStopBtn" className="danger">Dừng băng chuyền</button>
            <a href="/console#cameraTest">Chọn nguồn camera</a>
          </div>
        </div>
        <p id="statusLine" className="status-line" role="status">Sẵn sàng thu thập dữ liệu. Phím tắt: E = Chụp trống, O hoặc Space = Chụp có vật.</p>
      </div>

      <div className="card">
        <h2>Bảng chụp dữ liệu</h2>

        <div className="big-actions">
          <button id="capEmptyBtn" className="btn-empty">Chụp băng chuyền TRỐNG [E]</button>
          <button id="capObjectBtn" className="btn-object">Chụp CÓ VẬT [O / Space]</button>
        </div>

        <div className="panel">
          <div className="card-head">
            <strong style={{ fontSize: ".92rem" }}>Nhãn phụ cho ảnh CÓ VẬT</strong>
          </div>
          <div className="row" id="subcatGroup">
            <button type="button" className="pill active" data-sub="normal">Bình thường</button>
            <button type="button" className="pill" data-sub="multi">Nhiều vật</button>
            <button type="button" className="pill" data-sub="rotated">Xoay góc</button>
            <button type="button" className="pill" data-sub="hard_light">Chói / tối</button>
            <button type="button" className="pill" data-sub="damaged">Hàng lỗi / móp</button>
          </div>
          <input id="noteInput" type="text" aria-label="Ghi chú ảnh" placeholder="Ghi chú tùy chọn (ví dụ: trụ tím QR góc 45°, đèn phòng tắt...)" />
        </div>

        <div className="panel">
          <div className="card-head">
            <strong style={{ fontSize: ".95rem" }}>Chụp liên tiếp</strong>
            <span id="burstBadge" className="badge">Đang tắt</span>
          </div>
          <div className="row">
            <label className="row">Loại
              <select defaultValue="object" id="burstCategory">
                <option value="empty">Băng chuyền TRỐNG</option>
                <option value="object">CÓ VẬT</option>
              </select>
            </label>
            <label className="row">Chu kỳ
              <select defaultValue="500" id="burstInterval">
                <option value="250">0.25 giây</option>
                <option value="500">0.5 giây</option>
                <option value="1000">1.0 giây</option>
              </select>
            </label>
            <label className="row">Số tấm
              <select defaultValue="20" id="burstCount">
                <option value="10">10 tấm</option>
                <option value="20">20 tấm</option>
                <option value="30">30 tấm</option>
                <option value="50">50 tấm</option>
                <option value="0">Đến khi bấm dừng</option>
              </select>
            </label>
          </div>
          <div className="row">
            <button id="burstStartBtn" className="btn-burst">Bắt đầu chụp liên tiếp</button>
            <button id="burstStopBtn" className="danger" disabled>Dừng chụp</button>
          </div>
        </div>

        <p className="muted">
          Thư mục lưu ảnh <code id="storageDir">ai_training/real_captures/</code>
        </p>
      </div>
    </section>
  );
}

function Gallery() {
  return (
    <section className="card">
      <div className="card-head">
        <h2>Thư viện ảnh vừa chụp (<span id="galleryCount">0</span>)</h2>
        <div className="row">
          <div className="row" id="filterCatGroup">
            <button type="button" className="pill active" data-fcat="">Tất cả</button>
            <button type="button" className="pill" data-fcat="empty">Trống</button>
            <button type="button" className="pill" data-fcat="object">Có vật</button>
          </div>
          <div className="row" id="filterCamGroup">
            <button type="button" className="pill active" data-fcam="">Mọi cam</button>
            <button type="button" className="pill" data-fcam="cam1">Cam 1</button>
            <button type="button" className="pill" data-fcam="cam2">Cam 2</button>
          </div>
          <button id="refreshBtn">Tải lại</button>
          <button id="clearFilterBtn" className="danger">Xóa theo bộ lọc</button>
        </div>
      </div>
      <div id="galleryGrid" className="gallery-grid"></div>
    </section>
  );
}
