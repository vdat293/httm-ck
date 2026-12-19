import jsQR from "jsqr";

export function setupScanner(receive, error) {
  const video = document.getElementById("scanner");
  const button = document.getElementById("pairScan");
  const file = document.getElementById("qrFile");
  const canvas = document.createElement("canvas");
  const context = canvas.getContext("2d", { willReadFrequently: true });
  let turn = 0, timer;

  function stop() {
    turn++;
    clearTimeout(timer);
    video.srcObject?.getTracks().forEach(track => track.stop());
    video.srcObject = null;
    video.hidden = true;
    button.textContent = "Quét mã QR của trạm";
  }
  function decode(source, w, h) {
    if (!w || !h) return false;
    const scale = Math.min(1, 960 / Math.max(w, h));
    canvas.width = Math.round(w * scale);
    canvas.height = Math.round(h * scale);
    context.drawImage(source, 0, 0, canvas.width, canvas.height);
    const pixels = context.getImageData(0, 0, canvas.width, canvas.height);
    const result = jsQR(pixels.data, pixels.width, pixels.height);
    if (result) { stop(); receive(result.data); return true; }
    return false;
  }
  button.onclick = async () => {
    if (!video.hidden) return stop();
    const id = ++turn;
    error("");
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" }, audio: false });
      if (id !== turn) { stream.getTracks().forEach(track => track.stop()); return; }
      video.srcObject = stream;
      video.hidden = false;
      button.textContent = "Dừng quét";
      await video.play();
      function tick() {
        if (id !== turn) return;
        if (!decode(video, video.videoWidth, video.videoHeight)) timer = setTimeout(tick, 200);
      }
      tick();
    } catch {
      if (id === turn) { stop(); error("Không mở được camera. Chọn ảnh mã QR hoặc nhập địa chỉ trạm."); }
    }
  };
  file.onchange = async () => {
    const selected = file.files[0];
    if (!selected) return;
    file.value = "";
    stop();
    const url = URL.createObjectURL(selected);
    try {
      const image = new Image();
      image.src = url;
      await image.decode();
      if (!decode(image, image.naturalWidth, image.naturalHeight)) error("Không tìm thấy mã QR trong ảnh.");
    } catch { error("Không đọc được ảnh."); }
    finally { URL.revokeObjectURL(url); }
  };
  return stop;
}
