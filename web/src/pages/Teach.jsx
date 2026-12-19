import { useLayoutEffect } from "react";
import { setupTeach } from "../controllers/Teach.js";
import "./Teach.css";

export default function Teach() {
  useLayoutEffect(() => { setupTeach(); }, []);
  return (
    <>
      <header>
        <div className="page-tools">
          <h1>Dạy điểm gắp</h1>
          <div className="row">
            <span id="serial" className="tag">Đang kết nối…</span>
            <button className="danger" id="stop">Dừng khẩn cấp</button>
          </div>
        </div>
      </header>
      <main>
        <div className="bar intro">
          <div className="row">
            <a href="#stage">Chụp điểm</a>
            <a href="#poseEditor">Chỉnh góc</a>
            <a href="#library">Mẫu đã lưu</a>
          </div>
          <div className="row">
            <label
              >Camera
              <select id="slot">
                <option value="0">01</option>
                <option value="1">02</option>
              </select></label
            >
            <label
              >Bộ mẫu
              <input id="group" list="groups" defaultValue="Mặc định" maxLength="60" autoComplete="off" /></label
            ><datalist id="groups"></datalist>
          </div>
        </div>
        <div className="grid">
          <CapturePoint />
          <div className="stack">
            <JointPanel />
            <TeachingTools />
          </div>
        </div>
        <SampleLibrary />
        <dialog id="photo">
          <div className="bar"><b id="caption"></b><button id="close">Đóng</button></div>
          <canvas id="large"></canvas>
          <p id="photoXYZ"></p>
        </dialog>
      </main>
    </>
  );
}

function CapturePoint() {
  return (
    <section>
      <div className="bar">
        <h2>Băng chuyền</h2>
        <span id="coord">X — &nbsp; Y — px</span>
      </div>
      <div className="stage" id="stage">
        <img id="image" alt="Ảnh băng chuyền" /><canvas id="overlay" width="640" height="480"></canvas
        ><span id="badge">● TRỰC TIẾP</span>
      </div>
      <div className="row actions">
        <button id="capture" className="primary">Chụp ảnh + 6 góc</button
        ><button id="preview">Chụp để nội suy</button><button id="back" disabled>Trực tiếp</button>
      </div>
      <div className="hint" id="trialPanel">
        <div className="row" id="edgeModes">
          <button id="topEdge" aria-pressed="false">Dạy mép trên</button>
          <button id="bottomEdge" aria-pressed="false">Dạy mép dưới</button>
          <button id="freeEdge" aria-pressed="true">Tự chọn</button>
        </div>
        <p id="edgeGuide" role="status" hidden></p>
        <div className="row">
          <button id="trial" className="primary">Ghi tâm trụ để gắp tự động</button>
          <button id="retakeOpen" hidden>Ghi lại kẹp mở</button>
          <button id="cancelTrial" hidden>Hủy mẫu</button>
        </div>
        <p id="trialHelp">Dừng băng, đặt trụ tím tại một góc vùng gắp, để tay máy ngoài ảnh rồi ghi tâm.
          Tiếp theo ghi kẹp mở tại điểm gắp, góc gắp và góc nâng. Các nút ghi chỉ đọc dữ liệu.</p>
      </div>
      <div className="hint" id="verification">
        <div className="bar">
          <b id="viewState">Đang kiểm tra khung camera…</b> <button id="recheck">Kiểm tra lại</button>
        </div>
        <p id="objectState"></p>
        <p id="tagState"></p>
        <button id="newRef" hidden>Lưu khung gốc cho bộ mới</button>
        <small
          >Tự ưu tiên ArUco, dự phòng bằng 5 mốc tự nhiên. Vùng xanh dùng mẫu có cả góc gắp và góc nâng.</small
        >
        <details>
          <summary>Hướng dẫn đặt mã ArUco</summary>
          <div className="bar" style={{ margin: "10px 0" }}>
            <a href="/teach/aruco.pdf" target="_blank" rel="noopener">Tải bản in A4 · 4 mã ↗</a>
            <label><input id="guide" type="checkbox" /> Hiện gợi ý trên ảnh</label>
          </div>
          <p>
            Chọn một bộ 0–3. Dán phẳng trên giá cố định cùng mặt phẳng quanh vùng gắp, theo thứ tự các ô
            xanh. Giữ trống các ô cam và không dán lên băng chạy.
          </p>
          <p style={{ marginTop: "8px" }}>
            Khi băng dừng và ảnh trực tiếp thấy đủ bốn mã cùng năm mốc gốc, hệ thống tự lưu một lần sau ba
            ảnh ổn định. Giữ nguyên vị trí mã. Nếu bị che, hệ thống thử dùng mốc tự nhiên và dừng tính góc
            khi hai cách đo mâu thuẫn.
          </p>
        </details>
      </div>
      <div className="hint" id="message" role="status">
        Căn kẹp đúng điểm cần dạy, giữ tay đứng yên rồi chụp. Chọn tâm vật trên ảnh để lưu mẫu.
      </div>
      <div className="bar" id="controls" hidden>
        <div className="row">
          <label>X <input type="number" id="x" min="0" style={{ width: "78px" }} /></label
          ><label>Y <input type="number" id="y" min="0" style={{ width: "78px" }} /></label>
        </div>
        <button id="save" className="primary" disabled>Lưu điểm mẫu</button>
      </div>
    </section>
  );
}

function JointPanel() {
  return (
    <section>
      <div className="bar">
        <h2>Góc từng khớp</h2>
        <span className="dim" id="stamp">ESP32</span>
      </div>
      <div id="joints"></div>
      <p id="xyz"></p>
      <p id="issue" className="warn"></p>
      <p id="predictNote"></p>
      <small>ESP32 báo góc lệnh. Vị trí cơ khí thực tế cần kiểm tra trực tiếp.</small>
      <div id="poseEditor" style={{ marginTop: "16px" }}></div>
      <details id="jog">
        <summary>Nhích tay thủ công</summary>
        <p style={{ margin: "10px 0" }}>
          Nút − / + làm tay robot di chuyển thật. Kiểm tra khoảng trống trước khi nhấn.
        </p>
        <label
          >Bước góc
          <select id="step">
            <option>2</option>
            <option>5</option>
            <option>10</option>
          </select>
          ° · S5 luôn nhích 3°</label
        >
        <div id="moves"></div>
      </details>
    </section>
  );
}

function TeachingTools() {
  return (
    <section>
      <div className="bar">
        <h2>Vùng nội suy</h2>
        <span className="tag" id="count">0 mẫu</span>
      </div>
      <p id="coverage"></p>
      <div className="legend"><i>● Điểm đã lưu</i><i>△ Vùng nội suy</i><i>⊕ Điểm chọn</i></div>
      <details>
        <summary>Cách lấy mẫu chính xác</summary>
        <p style={{ marginTop: "8px" }}>
          Dạy ít nhất 3 điểm không thẳng hàng. Nên thêm điểm ở bốn góc và giữa vùng gắp. Giữ cùng độ
          cao, hướng vật và trạng thái kẹp. Đổi tên bộ mẫu khi di chuyển camera hoặc thay loại vật.
        </p>
        <p style={{ marginTop: "8px" }}>
          Chọn “Chụp để nội suy” rồi bấm vào ảnh để xem S0–S5. Hai mẫu đã gắp cho phép ước tính dọc đoạn
          nối. Từ ba điểm không thẳng hàng, trang nội suy trong các tam giác. Kết quả không tự điều
          khiển tay.
        </p>
      </details>
    </section>
  );
}

function SampleLibrary() {
  return (
    <section id="library">
      <div className="bar">
        <h2>Ảnh và góc đã lưu</h2>
        <small id="source"></small>
      </div>
      <p id="trialNote" hidden>
        Mẫu đã thử dùng tâm vật trước khi gắp và góc lúc kẹp. Bấm ảnh để xem góc nâng và thời điểm chụp.
      </p>
      <div className="scroll">
        <table hidden id="table">
          <thead>
            <tr>
              <th>Ảnh</th>
              <th>Điểm</th>
              <th>X, Y (px)</th>
              <th>S0</th>
              <th>S1</th>
              <th>S2</th>
              <th>S3</th>
              <th>S4</th>
              <th>S5</th>
              <th>Thời gian</th>
              <th></th>
            </tr>
          </thead>
          <tbody id="rows"></tbody>
        </table>
      </div>
      <p id="empty">Chưa có điểm nào trong bộ mẫu này.</p>
    </section>
  );
}
