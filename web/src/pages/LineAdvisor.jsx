import { useEffect, useRef, useState } from "react";
import { api } from "../controllers/lineApi.js";

export function DifficultAngle({ info, active }) {
  if (!info) return null;
  const m = info.measurement || {};
  const title = info.allowed ? (active ? "Ngoài vùng dạy · Auto đang nội suy mở rộng" : "Ngoài vùng dạy")
    : "Góc khó · Đã dừng trước khi hạ tay";
  return (
    <div className="angleNotice" role="status">
      <strong>{title}</strong>
      {m.fx != null && m.fy != null && <span> · fx={m.fx}, fy={m.fy}</span>}
      {m.raw_px && <span> · ({m.raw_px.join(", ")} px)</span>}
      {m.angle_deg != null && <span> · {m.angle_deg}°</span>}
      <p>{info.message}</p>
      <p>{info.status === "analyzing" ? "Đang phân tích số đo…"
        : info.source === "deepseek" ? "DeepSeek · " + info.reason : info.note}</p>
      <p>{info.recommendation}</p>
    </div>
  );
}

function resultText(result) {
  const belt = result.measurements?.conveyor;
  const c = belt?.corners_px;
  return [
    result.message,
    c && "Băng chuyền · " + [c.top_left, c.top_right, c.bottom_right, c.bottom_left]
      .map(point => "(" + point.join(", ") + ")").join(" · ") + " · " + belt.angle_deg + "°",
    ...(result.measurements?.box_lifts || []).map(p =>
      "Hộp IR · tâm (" + p.center_px.join(", ") + ") · gắp [" + p.grasp_deg.join(", ") +
      "] · nâng [" + p.lift_deg.join(", ") + "]" +
      (p.current_offset_px == null ? "" : " · lệch " + p.current_offset_px + " px") +
      (p.arrival_verified ? " · đã xác nhận thả" : " · chưa xác nhận vào khay")),
    result.source === "deepseek" ? "DeepSeek · " + result.reason : result.note,
    result.recommendation,
  ].filter(Boolean).join("\n");
}

export function Advisor({ slot, enabled, blocked, setAnchors, advisor, setAdvisor, active }) {
  const [service, setService] = useState(null);
  const [overlay, setOverlay] = useState(false);
  const [message, setMessage] = useState("");
  const [report, setReport] = useState("");
  const [automatic, setAutomatic] = useState(false);
  const [busy, setBusy] = useState(false);
  const episode = useRef(false);
  useEffect(() => {
    api("line/advisor").then(setService).catch(() => setService({ configured: false }));
  }, []);
  useEffect(() => {
    if (!enabled || !overlay) return;
    let closed = false, timer;
    async function measure() {
      try {
        const result = await api("line/anchors?slot=" + slot);
        if (closed) return;
        setAnchors({ slot, measurements: result.measurements });
        setMessage(result.message);
      } catch (error) {
        if (closed) return;
        setAnchors(null);
        setMessage(error.message);
      }
      timer = setTimeout(measure, 850);
    }
    measure();
    return () => { closed = true; clearTimeout(timer); setAnchors(null); };
  }, [enabled, overlay, slot, setAnchors]);

  async function analyze() {
    if (busy || !enabled) return;
    setBusy(true);
    setReport("");
    try {
      const result = await api("line/advisor?slot=" + slot, "POST", undefined, true);
      setReport(resultText(result));
      if (["restore_view", "clear_view"].includes(result.action)) setOverlay(true);
    } catch (error) {
      setReport(error.message);
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    if (!blocked || !automatic) episode.current = false;
    else if (enabled && !busy && !episode.current) {
      episode.current = true;
      analyze();
    }
  }, [enabled, blocked, automatic, busy]);

  return (
    <details className="manual advisor">
      <summary>Căn camera và hỗ trợ DeepSeek · {service?.configured ? service.model : "Đo tại máy"}</summary>
      <div className="row">
        <button disabled={!enabled || busy} onClick={analyze}>{busy ? "Đang phân tích…" : "Phân tích độ lệch"}</button>
        <label><input type="checkbox" checked={overlay} disabled={!enabled}
          onChange={e => setOverlay(e.target.checked)} /> Căn mốc trên ảnh</label>
        <label><input type="checkbox" checked={advisor} disabled={active || !service?.configured}
          onChange={e => setAdvisor(e.target.checked)} /> Hỗ trợ Hộp IR khi gắp</label>
        <label><input type="checkbox" checked={automatic} disabled={!service?.configured}
          onChange={e => setAutomatic(e.target.checked)} /> Tự phân tích khi Auto bị chặn</label>
      </div>
      <small>Khi có khóa, phân tích gửi số đo và mẫu góc cho DeepSeek, có thể phát sinh phí. Ảnh và mã QR ở lại trạm.</small>
      {overlay && enabled && <p>Mốc chuẩn màu xanh, mốc hiện tại màu vàng. {message}</p>}
      {enabled && report && <p role="status">{report}</p>}
    </details>
  );
}
