import { useLayoutEffect, useRef, useState } from "react";
import { setupConsole } from "../controllers/Console.js";
import "./Console.css";

export default function Console() {
  const controls = useRef(null);
  const [online, setOnline] = useState(false);
  const [portsAvailable, setPortsAvailable] = useState(false);
  useLayoutEffect(() => {
    controls.current = setupConsole(setOnline, setPortsAvailable);
  }, []);
  return (
    <>
      <a className="skip" href="#main">Đến nội dung kiểm thử</a>
      <header className="site-head">
        <div className="head-content">
          <div className="card-head">
            <h1>Thiết lập và kiểm thử</h1>
            <div className="row">
              <span id="connBadge" className="badge err">ESP32 chưa kết nối</span>
              <select id="portSelect" aria-label="Cổng serial ESP32"><option value="">Chưa có cổng</option></select>
              <button id="connectButton" className="primary" onClick={() => controls.current.connectPort()} disabled={!portsAvailable}>Kết nối</button>
              <button className="btn-estop" onClick={() => controls.current.systemEstop()}>Dừng khẩn cấp</button>
            </div>
          </div>
          <p id="hardwareNotice" role="status"></p>
        </div>
      </header>
      <main className="layout" id="main">
        <details className="card overview">
          <summary>Quy trình phân loại bưu kiện</summary>
          <ol className="flow" role="list">
            <li>
              <svg viewBox="0 0 36 36" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true"><rect x="4" y="10" width="28" height="20" rx="4"/><circle cx="18" cy="20" r="5"/><path d="M11 10l3-5h8l3 5m1 5h3"/></svg>
              <h3>Đọc mã vận đơn</h3>
              <p>Camera 1 đọc QR hoặc mã vạch để chọn khay BAC, TRUNG, NAM hoặc ERROR.</p>
            </li>
            <li>
              <svg viewBox="0 0 36 36" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true"><path d="M13 5H5v8m18-8h8v8M5 23v8h8m18-8v8h-8M18 11v14m-7-7h14"/><rect x="10" y="10" width="16" height="16" rx="2" opacity=".5"/></svg>
              <h3>Tìm tâm bưu kiện</h3>
              <p>Trừ ảnh nền để lấy khung bao và tâm (u, v) theo px. Bốn mốc trên ảnh cho phép đổi sang (X, Y) mm.</p>
            </li>
            <li>
              <svg viewBox="0 0 36 36" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true"><rect x="3" y="19" width="30" height="10" rx="5"/><path d="M7 15h13V5H7zm18-7h7m-4-4 4 4-4 4M8 24h2m7 0h2m7 0h2"/></svg>
              <h3>Phát hiện và dừng</h3>
              <p>IR 1 báo khi vật đi qua. Dừng băng chuyền trước khi điều khiển tay hoặc dạy điểm gắp.</p>
            </li>
            <li>
              <svg viewBox="0 0 36 36" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true"><path d="M3 31h17M8 30l2-11 8-13 12 7-2 7m-7-6 9-1m-7 7h9v5l-3 3m-6-8v5l3 3"/><circle cx="10" cy="19" r="3"/><circle cx="18" cy="6" r="3"/></svg>
              <h3>Đưa tay đến điểm gắp</h3>
              <p>Thử 6 khớp và kẹp. <a href="#sampleTest">Dạy điểm mẫu</a> là cách dễ làm. <a href="#armCalibration">Hiệu chuẩn XYZ</a> dành cho điều khiển theo mm.</p>
            </li>
          </ol>
        </details>
        <section className="stack" aria-labelledby="readyHeading">
          <h2 id="readyHeading">Kiểm tra sẵn sàng</h2>
          <ul className="readiness" role="list">
            <li><small>ESP32 UART</small><strong id="readyUart">Chờ trạng thái</strong></li>
            <li><small>Camera 1</small><strong id="readyCamera">Chờ trạng thái</strong></li>
            <li><small>An toàn băng chuyền</small><strong id="readyBelt">Chờ xác nhận dừng</strong></li>
            <li><small>Định vị · 4 mốc mm</small><strong id="readyPick">Đang tải</strong></li>
            <li><small>Điểm mẫu nội suy</small><strong id="readySamples">Đang tải</strong></li>
          </ul>
        </section>
        <nav className="test-nav" id="tools" aria-label="Chọn nhóm thiết lập">
          <a href="#cameraTest"><span className="step-num">1</span> Camera và mã</a>
          <a href="#visionTest"><span className="step-num">2</span> Định vị vật</a>
          <a href="#beltTest"><span className="step-num">3</span> Băng chuyền và IR</a>
          <a href="#armTeaching"><span className="step-num">4</span> Cánh tay và kẹp</a>
          <a href="#sampleTest"><span className="step-num">5</span> Mẫu và gắp thả</a>
          <a href="#uartTest"><span className="step-num">6</span> Nhật ký UART</a>
          <a href="#allTests" id="allTests">Xem tất cả</a>
        </nav>

        <CameraTools controls={controls} />

        <VisionTools />

        <ConveyorTools online={online} controls={controls} />

        <ArmTools />

        <SampleTools />

        <UartTools controls={controls} />
        <a id="backToTools" href="#tools">↑ Chọn nhóm thiết lập</a>
      </main>
    </>
  );
}

function CameraTools({ controls }) {
  return (
    <section className="card test-section" id="cameraTest" aria-labelledby="cameraHeading">
      <div className="card-head">
        <h2 className="step-title" id="cameraHeading"><span className="step-num">1</span> Camera và đọc mã vận đơn</h2>
        <div className="row">
          <button id="refreshCameras">Tìm lại camera</button>
          <button id="modeBtn" onClick={() => controls.current.toggleCamMode()} aria-describedby="modeHelp" aria-pressed="false">Chế độ camera</button>
        </div>
      </div>
      <p className="muted" id="modeHelp"><strong>Song song</strong> đọc cả hai luồng đồng thời. Nếu mất hình hoặc FPS giảm, chuyển sang <strong>Giảm tải USB / Luân phiên</strong> để hai camera chia sẻ kết nối tốt hơn.</p>
      <div className="grid-2">
        <article className="panel stack">
          <div className="card-head">
            <h3>Camera 1 · Chính trên băng chuyền</h3>
            <span id="cam0Fps" className="badge">Chờ hình</span>
          </div>
          <p className="muted">Nguồn ảnh để đọc mã, định vị vật ở Bước 2 và dạy điểm mẫu ở Bước 5.</p>
          <label className="row">Nguồn hình <select id="cam0Select" onChange={event => controls.current.selectCam(0, event.target.value)}><option value="">Đang tải</option></select></label>
          <div className="cam-preview">
            <img id="cam0Img" className="cam-img" alt="Luồng hình Camera 1" />
            <canvas id="cam0ScanOverlay" className="scan-overlay" aria-hidden="true"></canvas>
          </div>
          <p id="cam0ScanStatus" className="scan-status">Đang chờ khung hình để đọc mã.</p>
          <ul id="cam0ScanResults" className="scan-results" aria-live="polite"></ul>
        </article>
        <article className="panel stack">
          <div className="card-head">
            <h3>Camera 2 · Phụ / góc quan sát</h3>
            <span id="cam1Fps" className="badge">Chờ hình</span>
          </div>
          <p className="muted">Quan sát thêm một góc và đối chiếu kết quả đọc mã.</p>
          <label className="row">Nguồn hình <select id="cam1Select" onChange={event => controls.current.selectCam(1, event.target.value)}><option value="">Đang tải</option></select></label>
          <div className="cam-preview">
            <img id="cam1Img" className="cam-img" alt="Luồng hình Camera 2" />
            <canvas id="cam1ScanOverlay" className="scan-overlay" aria-hidden="true"></canvas>
          </div>
          <p id="cam1ScanStatus" className="scan-status">Đang chờ khung hình để đọc mã.</p>
          <ul id="cam1ScanResults" className="scan-results" aria-live="polite"></ul>
        </article>
      </div>
    </section>
  );
}

function VisionTools() {
  return (
    <section className="card test-section" id="visionTest" aria-labelledby="pickHeading">
      <div className="card-head">
        <h2 className="step-title" id="pickHeading"><span className="step-num">2</span> Tách nền và định vị vật (2 Cam USB)</h2>
        <div className="row">
          <label className="row">Camera <select defaultValue="0" id="pickCamSlot"><option value="0">Camera 1 (Slot 0)</option><option value="1">Camera 2 (Slot 1)</option></select></label>
          <label className="row">Bộ định vị <select defaultValue="auto" id="pickDetector"><option value="auto">Tự động (Nền + YOLO-OBB)</option><option value="background">Tách nền chống bóng</option><option value="yolo">YOLO-OBB (2 Cam USB)</option></select></label>
        </div>
      </div>
      <p className="callout">Hỗ trợ tách nền chống bóng đổ (không dính dây/khung nhôm), tự nhận vùng băng chuyền xanh và mô hình YOLO11n-OBB huấn luyện cho cả 2 camera USB.</p>
      <ol className="steps-grid" role="list">
        <li>
          <strong>1. Chụp nền trống</strong>
          <p>Dừng băng chuyền và lấy vật ra khỏi camera đang chọn.</p>
          <div className="row">
            <button id="pickBackground" disabled aria-describedby="pickGate">Chụp nền trống</button>
            <button id="pickAutoBelt" disabled aria-describedby="pickGate">Tự nhận vùng băng chuyền</button>
          </div>
        </li>
        <li>
          <strong>2. Tùy chọn định vị</strong>
          <p>Có thể định vị nhiều vật cùng lúc và chọn vật mục tiêu để kiểm tra hoặc gắp thả.</p>
          <label><input id="pickAllowMultiple" type="checkbox" defaultChecked /> Cho phép định vị nhiều vật</label>
        </li>
        <li>
          <strong>3. Kiểm tra &amp; theo dõi trực tiếp</strong>
          <p>Chụp thử 1 khung hình hoặc bật theo dõi liên tục tọa độ tâm, OBB và góc xoay.</p>
          <div className="row">
            <button id="pickPreview" className="primary" disabled aria-describedby="pickGate">Thử định vị</button>
            <button id="pickLiveToggle" disabled aria-pressed="false">Theo dõi liên tục</button>
          </div>
        </li>
      </ol>
      <p id="pickGate" className="scan-status" role="status"></p>
      <div className="grid-2">
        <div className="panel">
          <h3>Kết quả định vị</h3>
          <dl className="metrics" aria-live="polite">
            <dt>Trạng thái</dt><dd id="pickResultStatus">Chưa thử định vị</dd>
            <dt>Bộ định vị</dt><dd id="pickResultDetector">—</dd>
            <dt>Tâm thân (u, v)</dt><dd id="pickResultPixels">—</dd>
            <dt>Tâm nắp sáng</dt><dd id="pickResultTop">—</dd>
            <dt>Góc xoay OBB</dt><dd id="pickResultAngle">—</dd>
            <dt>Thực (X, Y)</dt><dd id="pickResultMm">—</dd>
            <dt>Khay phân loại</dt><dd><span id="pickResultZone">—</span></dd>
          </dl>
        </div>
        <div className="panel stack">
          <h3>Ký hiệu &amp; danh sách vật phát hiện</h3>
          <ul className="legend">
            <li><span className="swatch" aria-hidden="true"></span> Khung xanh lá · Vật được chọn</li>
            <li><span className="swatch yellow" aria-hidden="true">+</span> Dấu cộng vàng · Tâm thân (u, v)</li>
            <li><span className="swatch blue" aria-hidden="true"></span> Khung xanh dương · Vùng băng chuyền / 4 mốc</li>
            <li><span className="swatch edge" aria-hidden="true"></span> Khung vàng nét đứt · Vật chạm mép</li>
          </ul>
          <ul id="pickObjectList" className="scan-results" aria-live="polite"></ul>
        </div>
      </div>
      <details className="pick-config" id="pickConfig">
        <summary>Hiệu chuẩn 4 mốc để đổi px → mm</summary>
        <div className="grid-2">
          <figure className="graphic">
            <svg viewBox="0 0 390 230" role="img" aria-labelledby="marksTitle">
              <title id="marksTitle">Thứ tự chọn mốc từ gốc sang cộng X, góc đối diện rồi cộng Y</title>
              <defs><marker id="pickArrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M0 0 10 5 0 10Z" fill="#7ddbf4"/></marker></defs>
              <path d="M104 172H289V61H104Z" fill="#153f60" stroke="#54c9ff" strokeWidth="3"/>
              <path d="M104 172V23" fill="none" stroke="#7ddbf4" strokeWidth="2" markerEnd="url(#pickArrow)"/>
              <path d="M104 172H363" stroke="#7ddbf4" strokeWidth="2" markerEnd="url(#pickArrow)"/>
              <g fill="#54c9ff"><circle cx="104" cy="172" r="6"/><circle cx="289" cy="172" r="6"/><circle cx="289" cy="61" r="6"/><circle cx="104" cy="61" r="6"/></g>
              <text x="50" y="193">1 · Gốc (0, 0)</text><text x="235" y="193">2 · +X (X, 0)</text>
              <text x="219" y="48">3 · Đối diện (X, Y)</text><text x="32" y="48">4 · +Y (0, Y)</text>
              <text x="337" y="157">+X</text><text x="76" y="25">+Y</text>
              <text x="154" y="217">Rộng X (mm)</text><text x="22" y="122" className="muted-label">Sâu Y (mm)</text>
            </svg>
            <figcaption>Đo trên mặt phẳng cần định vị rồi chọn đúng bốn góc của hình chữ nhật theo thứ tự.</figcaption>
          </figure>
          <div className="stack">
            <div className="row">
              <button id="pickMark" disabled aria-describedby="pickMarkStatus">Chọn 4 mốc trên ảnh</button>
              <button id="pickCancelMark" hidden>Hủy chọn mốc</button>
            </div>
            <p id="pickMarkStatus" className="scan-status" role="status"></p>
            <div className="row">
              <label>Rộng X <input className="measure" id="pickWidth" type="number" min="0" step="any" /> mm</label>
              <label>Sâu Y <input className="measure" id="pickDepth" type="number" min="0" step="any" /> mm</label>
            </div>
            <label><input id="pickLight" type="checkbox" aria-describedby="pickLightHelp" /> Lấy tâm mặt nắp sáng</label>
            <p id="pickLightHelp" className="muted">Khi bưu kiện cao và camera nhìn nghiêng, tùy chọn này lấy tâm của mặt nắp sáng phía trên, giúp giảm lệch do phần thân xuất hiện trong ảnh.</p>
            <div className="row"><button id="pickSave" className="primary" disabled aria-describedby="pickSaveStatus">Lưu hiệu chuẩn</button><span id="pickSaveStatus" className="muted"></span></div>
          </div>
        </div>
      </details>
      <p id="pickNotice" className="scan-status" role="status"></p>
      <div id="pickFrame" className="pick-frame" hidden>
        <img id="pickImage" alt="Ảnh Camera 1 dùng để kiểm tra vị trí" />
        <canvas id="pickCanvas" tabIndex="-1" aria-label="Ảnh chọn mốc. Dùng phím mũi tên để di chuyển con trỏ, Enter để chọn, Escape để hủy." aria-describedby="pickMarkStatus"></canvas>
      </div>
    </section>
  );
}

function ConveyorTools({ online, controls }) {
  return (
    <section className="card test-section" id="beltTest" aria-labelledby="beltHeading">
      <h2 className="step-title" id="beltHeading"><span className="step-num">3</span> Băng chuyền và cảm biến IR 1</h2>
      <p className="callout warn">Phải bấm <strong>Dừng băng chuyền</strong> trước khi chỉnh cánh tay ở Bước 4 hoặc chụp điểm mẫu ở Bước 5.</p>
      <div className="grid-2">
        <div className="panel stack">
          <div className="card-head"><h3>Băng chuyền</h3><span id="beltBadge" className="badge">UNKNOWN</span></div>
          <dl className="metrics">
            <dt>Tốc độ thực</dt><dd id="beltRpm">—</dd>
            <dt>Tốc độ đặt qua UART</dt><dd id="beltSpeed">—</dd>
            <dt>Hướng quay</dt><dd id="beltDirection">—</dd>
          </dl>
          <p className="callout warn" id="beltStall" role="status" hidden><strong>BELT_STALL</strong> · ESP32 báo kẹt băng chuyền.</p>
        </div>
        <div className="panel stack">
          <div className="card-head"><h3>Cảm biến IR 1</h3><span className="row"><span id="irLamp" className="ir-lamp" aria-hidden="true"></span><span id="irBadge" className="badge">Chờ dữ liệu</span></span></div>
          <dl className="metrics">
            <dt>Chân GPIO</dt><dd id="irGpio">—</dd>
            <dt>Mức tín hiệu</dt><dd id="irLevel">—</dd>
            <dt>Sự kiện gần nhất</dt><dd id="irEvent">—</dd>
          </dl>
          <p className="muted">Khi băng chuyền dừng, đưa vật qua IR rồi lấy ra. Kiểm tra đèn chuyển giữa Có vật và Trống.</p>
        </div>
      </div>
      <p id="beltGate" className="scan-status" role="status"></p>
      <div className="row">
        <button disabled={!online} onClick={() => controls.current.sendCmd('SENSOR:STATUS')}>Đọc trạng thái IR</button>
        <button disabled={!online} onClick={() => controls.current.runHardware('/api/belt/dir/FWD')}>Chiều thuận</button>
        <button disabled={!online} onClick={() => controls.current.runHardware('/api/belt/dir/REV')}>Chiều ngược</button>
        <button className="primary" disabled={!online} onClick={() => controls.current.runHardware('/api/belt/start')}>Chạy băng chuyền</button>
        <button className="danger" onClick={() => controls.current.runHardware('/api/belt/stop')}>Dừng băng chuyền</button>
      </div>
      <div className="row">
        <label htmlFor="speedSlider">Đặt tốc độ</label>
        <input id="speedSlider" type="range" min="0" max="100" defaultValue="75" onInput={event => { document.getElementById("speedVal").value = event.target.value + "%"; }} />
        <output id="speedVal" htmlFor="speedSlider">75%</output>
        <button disabled={!online} onClick={() => controls.current.setBeltSpeed()}>Áp dụng tốc độ</button>
      </div>
    </section>
  );
}

function ArmTools() {
  return (
    <section className="card test-section" id="armTeaching" aria-labelledby="armHeading">
      <h2 className="step-title" id="armHeading"><span className="step-num">4</span> Cánh tay 6 DOF và kẹp</h2>
      <p className="callout" id="armJointStatus" role="status">Đang kiểm tra kết nối ESP32.</p>
      <div className="row">
        <button id="armRead" disabled>Đọc góc hiện tại</button>
        <a href="/teach">Chụp ảnh + 6 góc →</a>
        <button id="armHome" disabled>Về HOME</button>
      </div>
      <div id="poseEditor" className="panel"></div>
      <div className="grid-2">
        <figure className="graphic">
          <svg viewBox="0 0 555 310" role="img" aria-labelledby="robotTitle">
            <title id="robotTitle">Sơ đồ sáu khớp cánh tay và góc servo ESP32 báo về</title>
            <path d="M121 261h104v19H121Z" fill="#223b54" stroke="#7191ac" strokeWidth="2"/>
            <path d="M174 261v-51l61-132 109 67 76 17v32" fill="none" stroke="#426581" strokeWidth="26" strokeLinecap="round" strokeLinejoin="round"/>
            <path d="M174 261v-51l61-132 109 67 76 17v32" fill="none" stroke="#6193af" strokeWidth="10" strokeLinecap="round" strokeLinejoin="round"/>
            <path d="M420 195v34m-16 0h32m-16-5-22 15v17l9 6m13-38 22 15v17l-9 6" fill="none" stroke="#8dbcd1" strokeWidth="7" strokeLinecap="round"/>
            <g className="robot-joint" id="robotJoint0"><circle cx="174" cy="261" r="12"/><text x="28" y="273">S0 Đế</text><text x="28" y="292" className="muted-label" id="robotAngle0">—</text></g>
            <g className="robot-joint" id="robotJoint1"><circle cx="174" cy="210" r="12"/><text x="48" y="197">S1 Vai</text><text x="48" y="216" className="muted-label" id="robotAngle1">—</text></g>
            <g className="robot-joint" id="robotJoint2"><circle cx="235" cy="78" r="12"/><text x="126" y="46">S2 Khuỷu</text><text x="126" y="65" className="muted-label" id="robotAngle2">—</text></g>
            <g className="robot-joint" id="robotJoint3"><circle cx="344" cy="145" r="12"/><text x="312" y="111">S3 Cổ tay</text><text x="312" y="130" className="muted-label" id="robotAngle3">—</text></g>
            <g className="robot-joint" id="robotJoint4"><circle cx="420" cy="186" r="12"/><text x="443" y="171">S4 Xoay kẹp</text><text x="443" y="190" className="muted-label" id="robotAngle4">—</text></g>
            <g className="robot-joint" id="robotJoint5"><circle cx="420" cy="228" r="12"/><text x="448" y="241">S5 Kẹp</text><text x="448" y="260" className="muted-label" id="robotAngle5">—</text></g>
          </svg>
          <figcaption>Sơ đồ nhận diện khớp. Số độ là góc lệnh ESP32 báo về. Khớp vừa chỉnh được tô vàng.</figcaption>
        </figure>
        <div className="panel stack">
          <div className="card-head">
            <h3>Nhích từng khớp</h3>
            <label className="row">Bước góc <select id="armJointStep"><option>2</option><option>5</option><option>10</option></select> °</label>
          </div>
          <div id="armJointJog"></div>
        </div>
      </div>
      <div className="panel stack">
        <h3>S5 · Kẹp</h3>
        <dl className="grip-values">
          <div><dt>Góc mở</dt><dd id="gripOpen">—</dd></div>
          <div><dt>Hiện tại</dt><dd id="gripCurrent">—</dd></div>
          <div><dt>Góc đóng</dt><dd id="gripClose">—</dd></div>
        </dl>
        <p id="armGripStatus" className="scan-status"></p>
        <div className="row">
          <button className="primary" data-grip="open" disabled aria-describedby="armGripStatus">Mở kẹp</button>
          <button className="primary" data-grip="close" disabled aria-describedby="armGripStatus">Đóng kẹp</button>
        </div>
        <details className="pick-config">
          <summary>Dạy góc mở và góc đóng</summary>
          <ol><li>Nhích từng 3° tới độ mở mong muốn, rồi bấm <strong>Lưu góc mở</strong>.</li>
            <li>Nhích đến khi ngàm vừa giữ được vật, rồi bấm <strong>Lưu góc đóng</strong>.</li></ol>
          <div className="row">
            <button data-grip="step" data-delta="-3" disabled>−3°</button><button data-grip="step" data-delta="3" disabled>+3°</button>
            <button data-grip="save_open" disabled>Lưu góc mở</button><button data-grip="save_closed" disabled>Lưu góc đóng</button>
          </div>
        </details>
      </div>
      <p id="armNotice" className="scan-status" role="status"></p>
      <details className="pick-config" id="armXYZ">
        <summary>Điều khiển XYZ (mm) · Tùy chọn nâng cao</summary>
        <div className="stack">
          <p>Chỉ cần hiệu chuẩn XYZ nếu muốn di chuyển đầu kẹp thẳng theo trục X/Y/Z, tối đa 25 mm/lệnh và giữ nguyên góc nghiêng cổ tay. Để gắp theo ảnh Camera 1, có thể sang <a href="#sampleTest">Bước 5 · Dạy điểm mẫu</a>.</p>
          <p id="armXYZStatus" className="scan-status" role="status"></p>
          <div id="armAxes"></div>
          <div className="row">
            <label className="row">Bước XYZ <select id="armStep" defaultValue="5"><option>2</option><option>5</option><option>10</option><option>20</option><option>25</option></select> mm</label>
            <button className="primary" id="armMove" disabled aria-describedby="armXYZStatus">Di chuyển tới XYZ</button>
          </div>
        </div>
      </details>
      <details className="pick-config" id="armCalibration">
        <summary>Hiệu chuẩn động học XYZ · Tùy chọn nâng cao <span className="badge" id="armGeometryBadge">Đang tải</span></summary>
        <form className="stack" id="armGeometry">
          <h3>1. Đo sáu kích thước theo hình</h3>
          <div className="grid-2">
            <figure className="graphic">
              <svg viewBox="0 0 530 320" role="img" aria-labelledby="rzTitle">
                <title id="rzTitle">Hình chiếu bên R–Z. Các kích thước từ trục đế, mặt bàn và tâm các khớp. Cung góc minh họa chiều dương.</title>
                <defs><marker id="rzArrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M0 0 10 5 0 10Z" fill="#7ddbf4"/></marker><marker id="rzAngle" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M0 0 10 5 0 10Z" fill="#ffd270"/></marker></defs>
                <path d="M60 272H505" stroke="#7ddbf4" strokeWidth="2" markerEnd="url(#rzArrow)"/>
                <path d="M106 272V24" stroke="#7ddbf4" strokeWidth="2" markerEnd="url(#rzArrow)"/>
                <path d="M55 237H480" stroke="#ffd270" strokeDasharray="6 5" opacity=".8"/>
                <path d="M106 183H167M75 183H106M75 183V272m-5-89h10m-10 89h10M59 237v35m-5-35h10m-10 35h10M106 204h61m-61-5v10m61-10v10" fill="none" stroke="#92abc4" strokeWidth="1.5"/>
                <path d="M167 183H235M256 104l50-44M363 81l62-13" fill="none" stroke="#92abc4" strokeDasharray="5 4" strokeWidth="1.5"/>
                <path d="M167 183l89-79 107-23 62-39" fill="none" stroke="#7ddbf4" strokeWidth="7" strokeLinecap="round" strokeLinejoin="round"/>
                <path d="M209 183A42 42 0 0 0 198 155M289 75A44 44 0 0 1 299 95M414 70A53 53 0 0 0 408 53" fill="none" stroke="#ffd270" strokeWidth="2" markerEnd="url(#rzAngle)"/>
                <g fill="#d2f1ff" stroke="#0d2238" strokeWidth="2"><circle cx="167" cy="183" r="6"/><circle cx="256" cy="104" r="6"/><circle cx="363" cy="81" r="6"/><circle cx="425" cy="42" r="5"/></g>
                <text x="106" y="20">+Z</text><text x="495" y="260">+R</text><text x="114" y="294">Trục đế</text><text x="363" y="295">Mặt bàn · Z = 0</text>
                <text x="83" y="224">H</text><text x="11" y="258">Zmin</text><text x="129" y="224">d0</text>
                <text x="195" y="130">L1</text><text x="305" y="112">L2</text><text x="371" y="48">L3</text>
                <text x="216" y="170">θ1</text><text x="305" y="68">θ2 &lt; 0</text><text x="420" y="76">θ3</text>
                <text x="140" y="170" className="muted-label">Vai</text><text x="222" y="96" className="muted-label">Khuỷu</text>
                <text x="328" y="136" className="muted-label">Cổ tay</text><text x="435" y="43" className="muted-label">Tâm kẹp</text>
              </svg>
              <figcaption><strong>R–Z.</strong> θ1 lấy từ phương ngang +R, dương khi nâng lên. θ2 lấy từ phần kéo dài của khâu vai, 0° khi thẳng hàng. θ3 lấy từ phần kéo dài của cẳng tay. Chiều dương quay từ +R về +Z. d0 có dấu theo +R.</figcaption>
            </figure>
            <figure className="graphic">
              <svg viewBox="0 0 420 320" role="img" aria-labelledby="xyTitle">
                <title id="xyTitle">Hình chiếu từ trên. Góc đế dương quay ngược chiều kim đồng hồ từ trục X về trục Y.</title>
                <defs><marker id="xyArrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M0 0 10 5 0 10Z" fill="#7ddbf4"/></marker><marker id="xyAngle" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M0 0 10 5 0 10Z" fill="#ffd270"/></marker></defs>
                <circle cx="134" cy="224" r="36" fill="#223b54" stroke="#5e88a7" strokeWidth="2"/>
                <path d="M134 224H375" stroke="#7ddbf4" strokeWidth="2" markerEnd="url(#xyArrow)"/>
                <path d="M134 224V39" stroke="#7ddbf4" strokeWidth="2" markerEnd="url(#xyArrow)"/>
                <path d="M134 224L306 93" stroke="#7ddbf4" strokeWidth="6" markerEnd="url(#xyArrow)"/>
                <path d="M215 224A81 81 0 0 0 198 175" fill="none" stroke="#ffd270" strokeWidth="2.5" markerEnd="url(#xyAngle)"/>
                <circle cx="134" cy="224" r="6" fill="#f0f5ff"/>
                <text x="90" y="276">(0, 0) · Tâm trục đế</text><text x="248" y="248">+X · Mốc đế 0°</text>
                <text x="145" y="48">+Y · 90°</text><text x="220" y="202">θ0</text><text x="251" y="77">Hướng +R</text>
              </svg>
              <figcaption><strong>X–Y.</strong> Nhìn từ trên xuống, +Y lệch 90° ngược chiều kim đồng hồ so với +X. θ0 đo theo chiều đó, từ +X đến hướng +R của tay.</figcaption>
            </figure>
          </div>
          <div className="arm-size-fields" id="armSizes"></div>
          <h3>2. Đưa tay về một tư thế dễ đo</h3>
          <p>Nhích từng khớp đến tư thế dễ nhìn đường tâm các khâu, rồi đọc góc servo tại tư thế đó.</p>
          <div><button type="button" id="armReadReference" disabled aria-describedby="armJointStatus">Lấy góc servo hiện tại làm mốc</button></div>
          <h3>3. Nhập góc vật lý, chiều quay và giới hạn</h3>
          <p>Đo các góc θ0–θ3 ở cùng tư thế mốc. Nhích góc servo lên một chút. Chọn <strong>Thuận (+)</strong> nếu góc vật lý tăng theo quy ước trên hình, <strong>Ngược (−)</strong> nếu giảm.</p>
          <div className="table-wrap" tabIndex="0" role="region" aria-label="Bảng góc hiệu chuẩn các khớp">
            <table><thead><tr><th>Khớp</th><th>Servo tại mốc (°)</th><th>Góc vật lý (°)</th><th>Chiều</th><th>Min servo (°)</th><th>Max servo (°)</th></tr></thead><tbody id="armJoints"></tbody></table>
          </div>
          <div className="row"><button className="primary" type="submit" id="armSave" disabled aria-describedby="armCalStatus">Lưu hiệu chuẩn XYZ</button><p id="armCalStatus" className="scan-status" role="status"></p></div>
        </form>
      </details>
    </section>
  );
}

function SampleTools() {
  return (
    <section className="card test-section" id="sampleTest" aria-labelledby="sampleHeading">
      <p><a href="/teach">Mở trang chụp ảnh và nội suy 6 góc →</a></p>
      <h2 className="step-title" id="sampleHeading"><span className="step-num">5</span> Dạy điểm mẫu và nội suy tư thế gắp</h2>
      <div className="grid-2">
        <div className="panel stack">
          <h3>Dạy tay gắp theo ảnh Camera 1</h3>
          <p>Dạy ít nhất ba điểm cách nhau và không thẳng hàng để tạo vùng có diện tích. Hệ thống chia các điểm thành tam giác Delaunay. Khi tâm vật nằm trong một tam giác, tọa độ trọng tâm của vật xác định phần đóng góp của mỗi đỉnh vào góc servo dự đoán.</p>
          <p>Mỗi điểm có hai tư thế. <strong>Phía trên vật</strong> để tiếp cận mà không quét đổ vật, rồi <strong>Điểm tiếp xúc gắp</strong> để hạ ngàm tới đúng vị trí.</p>
        </div>
        <figure className="graphic">
          <svg viewBox="0 0 390 174" role="img" aria-labelledby="sampleDemoTitle">
            <title id="sampleDemoTitle">Ba điểm mẫu không thẳng hàng bao quanh tâm vật mới</title>
            <path d="M78 130 170 30 306 132Z" fill="#143f52" stroke="#61c8e7" strokeWidth="2"/>
            <path d="M78 130 183 97 170 30M183 97l123 35" fill="none" stroke="#ffd270" strokeDasharray="5 5" strokeWidth="2"/>
            <g fill="#71e8db"><circle cx="78" cy="130" r="6"/><circle cx="170" cy="30" r="6"/><circle cx="306" cy="132" r="6"/></g>
            <path d="M175 97h16m-8-8v16" stroke="#ffd270" strokeWidth="3"/>
            <text x="27" y="153">Điểm 1</text><text x="184" y="35">Điểm 2</text><text x="291" y="155">Điểm 3</text><text x="196" y="93">Vật mới</text>
          </svg>
          <figcaption>Vật nằm ngoài vùng đã dạy cần thêm điểm mẫu ở khu vực đó.</figcaption>
        </figure>
      </div>
      <p className="callout" id="sampleGate" role="status"></p>
      <ol className="steps-grid" id="sampleStepper" role="list" aria-label="Tiến trình dạy một điểm mẫu">
        <li><small id="sampleStep1">Chờ</small><strong>1. Chụp vật</strong><p>Chụp nền ở <a href="#visionTest">Bước 2</a>. Đặt một vật, đưa kẹp ra khỏi ảnh rồi ghi tâm (u, v) và ảnh sạch.</p><button id="sampleCapture" disabled aria-describedby="sampleGate">Chụp vật</button></li>
        <li><small id="sampleStep2">Chờ</small><strong>2. Ghi tư thế phía trên</strong><p>Dùng <a href="#armTeaching">Bước 4</a> đưa kẹp tới phía trên vật, chừa khoảng trống để tiếp cận.</p><button id="sampleAbove" disabled aria-describedby="sampleGate">Lưu tư thế phía trên</button></li>
        <li><small id="sampleStep3">Chờ</small><strong>3. Hạ kẹp tới điểm gắp</strong><p>Đưa ngàm tới điểm tiếp xúc rồi lưu góc 6 servo và ảnh lúc kẹp.</p><button id="sampleSave" className="primary" disabled aria-describedby="sampleGate">Lưu điểm gắp và ảnh</button></li>
      </ol>
      <p id="sampleDraftStatus" className="muted" role="status">Chưa có bản nháp.</p>
      <div className="row">
        <button id="sampleCancel" disabled>Hủy nháp đang dạy</button>
        <button id="samplePreview" disabled aria-describedby="samplePreviewGate">Xem trước nội suy</button>
        <span id="samplePreviewGate" className="muted"></span>
      </div>
      <p id="sampleNotice" className="scan-status" role="status"></p>
      <div id="sampleFrame" className="stack" hidden>
        <div className="pick-frame">
          <img id="sampleImage" alt="Ảnh Camera 1 với bản đồ các điểm mẫu" aria-describedby="sampleMapStatus" />
          <canvas id="sampleCanvas" aria-hidden="true"></canvas>
        </div>
        <ul className="legend">
          <li><span className="swatch dot" aria-hidden="true"></span> Đã có tư thế phía trên</li>
          <li><span className="swatch dot missing" aria-hidden="true"></span> Thiếu tư thế phía trên</li>
          <li><span className="swatch blue" aria-hidden="true"></span> Biên vùng đã dạy</li>
          <li><span className="swatch edge" aria-hidden="true"></span> Nối đỉnh nội suy với tâm vật</li>
        </ul>
        <p id="sampleMapStatus" className="muted"></p>
      </div>
      <div className="panel stack" id="samplePrediction" hidden>
        <h3>Góc servo nội suy</h3>
        <div className="table-wrap" tabIndex="0" role="region" aria-label="Bảng góc dự đoán của sáu servo">
          <table><thead><tr><th scope="col">Tư thế</th><th scope="col">Đế</th><th scope="col">Vai</th><th scope="col">Khuỷu</th><th scope="col">Cổ tay</th><th scope="col">Xoay kẹp</th><th scope="col">Kẹp</th></tr></thead>
          <tbody id="sampleAngles"></tbody></table>
        </div>
      </div>
      <details id="sampleRecords" className="pick-config" open>
        <summary id="sampleCount">Điểm đã lưu</summary>
        <ul id="sampleList" className="sample-list"></ul>
      </details>

      <details id="routeConfig" className="pick-config" open>
        <summary>Dạy tư thế trung chuyển, kẹp đóng &amp; 4 khay thả (<span id="routeCount">0/10</span>)</summary>
        <p className="muted">Dùng <a href="#armTeaching">Bước 4</a> đưa tay tới từng tư thế rồi bấm <strong>Lưu góc hiện tại</strong>. Nút <strong>Đi tới</strong> di chuyển mượt theo đoạn ≤14° và luôn giữ băng chuyền dừng.</p>
        <div className="table-wrap">
          <table>
            <thead><tr><th>Tư thế</th><th>Mô tả</th><th>Góc S0–S5 đã lưu</th><th>Thao tác</th></tr></thead>
            <tbody id="routeTableBody"></tbody>
          </table>
        </div>
      </details>

      <div className="panel stack" id="pickTestConsole">
        <div className="card-head">
          <h3>Test gắp thả (Chu trình tại chỗ &amp; Tự động băng chuyền)</h3>
          <span id="pickTestBadge" className="badge">Sẵn sàng</span>
        </div>
        <p className="muted">Chu trình tại chỗ dùng <code>ARM:MOVE</code> + <code>SERVO</code> nên băng chuyền luôn <strong>STOPPED</strong> và có thể ngắt ngay bằng <strong>E-STOP</strong>. Nên chạy <strong>Xem trước quỹ đạo</strong> trước khi bấm chạy thật.</p>
        <div className="row">
          <label className="row">Nguồn gắp <select defaultValue="samples" id="pickTestMode"><option value="samples">Điểm mẫu (Bước 5)</option><option value="calibrated">4 mốc mm (Bước 2)</option></select></label>
          <label className="row">Khay đích <select defaultValue="AUTO" id="pickTestZone"><option value="AUTO">Tự động theo mã</option><option value="BAC">BAC</option><option value="TRUNG">TRUNG</option><option value="NAM">NAM</option><option value="ERROR">ERROR</option></select></label>
          <label className="row">Định vị <select defaultValue="auto" id="pickTestDetector"><option value="auto">Tự động</option><option value="background">Tách nền</option><option value="yolo">YOLO-OBB</option></select></label>
          <label><input id="pickTestTopCenter" type="checkbox" /> Tâm nắp sáng</label>
          <label><input id="pickTestObbRotate" type="checkbox" /> Xoay S4 theo OBB</label>
        </div>
        <div className="row">
          <button id="pickDryRun">Xem trước quỹ đạo (Dry-run)</button>
          <button id="pickRunOnce" className="primary">Chạy test gắp thả 1 chu trình</button>
          <button id="pickCameraTrial">Thử dừng băng chuyền bằng camera</button>
          <button id="pickAutoStart">Bật gắp thả tự động</button>
          <button id="pickAutoStop" className="danger">Dừng tự động</button>
        </div>
        <p id="pickTestStatus" className="callout" role="status">Sẵn sàng thử gắp thả.</p>
        <div id="pickPlanBox" className="table-wrap" hidden>
          <table>
            <thead><tr><th>#</th><th>Bước</th><th>S0 Đế</th><th>S1 Vai</th><th>S2 Khuỷu</th><th>S3 Cổ tay</th><th>S4 Xoay</th><th>S5 Kẹp</th></tr></thead>
            <tbody id="pickPlanRows"></tbody>
          </table>
        </div>
      </div>
    </section>
  );
}

function UartTools({ controls }) {
  return (
    <section className="card test-section" id="uartTest" aria-labelledby="uartHeading">
      <div className="card-head">
        <h2 className="step-title" id="uartHeading"><span className="step-num">6</span> Nhật ký UART · 115200 baud</h2>
        <button onClick={() => controls.current.clearLogs()}>Xóa màn hình log</button>
      </div>
      <p id="uartGate" className="scan-status" role="status"></p>
      <div className="row" aria-label="Lệnh chẩn đoán nhanh" role="group">
        <button title="Kiểm tra phản hồi ESP32" onClick={() => controls.current.sendCmd('PING')}>PING</button>
        <button title="Đọc góc sáu servo" onClick={() => controls.current.sendCmd('GETPOS')}>GETPOS</button>
        <button title="Đọc trạng thái và RPM băng chuyền" onClick={() => controls.current.sendCmd('BELT:STATUS')}>BELT:STATUS</button>
        <button title="Đọc tín hiệu IR 1" onClick={() => controls.current.sendCmd('SENSOR:STATUS')}>SENSOR:STATUS</button>
        <button title="Kiểm tra firmware hỗ trợ XYZ" onClick={() => controls.current.sendCmd('ARM:CAPS')}>ARM:CAPS</button>
        <button title="Hỏi phiên bản giao thức UART" onClick={() => controls.current.sendCmd('PROTO?')}>PROTO?</button>
      </div>
      <ul className="legend">
        <li className="dir-TX"><strong>TX</strong> Gửi đi</li><li className="dir-RX"><strong>RX</strong> Nhận từ ESP32</li>
        <li className="dir-SYS"><strong>SYS</strong> Hệ thống</li><li className="dir-ERR"><strong>ERR</strong> Lỗi</li>
      </ul>
      <div id="logBox" className="log-box" role="region" aria-label="Nhật ký UART" tabIndex="0"></div>
      <form className="row" onSubmit={event => { event.preventDefault(); controls.current.sendCustomCmd(); }}>
        <input id="cmdInput" className="command-input" type="text" aria-label="Lệnh UART" placeholder="Nhập lệnh UART" autoComplete="off" />
        <button className="primary" type="submit">Gửi lệnh</button>
      </form>
    </section>
  );
}
