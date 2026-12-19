// Only a station origin is persisted. Authentication lives in this WebView's memory.
export function stationOrigin(input) {
  const invalid = "Dùng địa chỉ HTTPS trên trang QR kết nối của máy trạm.";
  let url;
  try { url = new URL(input.trim()); } catch { throw Error(invalid); }
  if (url.protocol !== "https:" || url.username || url.password || url.search || url.hash ||
      !["/", "/mobile", "/mobile/"].includes(url.pathname)) throw Error(invalid);
  return url.origin;
}

function encodedFile(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result.split(",")[1]);
    reader.onerror = () => reject(Error("Không đọc được ảnh."));
    reader.readAsDataURL(blob);
  });
}

export function stationTransport(base, http) {
  const origin = stationOrigin(base);
  let session = "", generation = 0;
  function clear() { session = ""; generation++; }

  async function request(path, options = {}) {
    const version = generation;
    const url = new URL(path, origin);
    if (url.origin !== origin || !/^\/(mobile|api)\//.test(url.pathname)) throw Error("Sai địa chỉ API.");
    const login = path === "/mobile/login";
    if (!login && path !== "/mobile/station" && !session) {
      throw Object.assign(Error("Vui lòng đăng nhập."), { status: 401 });
    }
    const headers = { "X-Station": "app", "Cache-Control": "no-store" };
    if (session && !login) headers.Authorization = "Bearer " + session;
    const args = { url: url.href, method: options.method || "GET", headers,
      disableRedirects: true, connectTimeout: 5000, readTimeout: 8500,
      responseType: options.image ? "blob" : "json" };
    if (options.body instanceof Blob) {
      headers["Content-Type"] = "image/jpeg";
      args.dataType = "file";
      args.data = await encodedFile(options.body);
    } else if (options.body !== undefined) {
      headers["Content-Type"] = "application/json";
      args.data = typeof options.body === "string" ? JSON.parse(options.body) : options.body;
    }
    const check = () => {
      if (version !== generation || options.signal?.aborted) throw Error("Đã hủy yêu cầu.");
    };
    check();
    let response;
    try { response = await http.request(args); }
    catch { throw Error("Không liên lạc được với trạm. Kiểm tra Wi-Fi, địa chỉ và chứng chỉ HTTPS."); }
    check();
    const { status, data } = response;
    if (status < 200 || status >= 300 || data?.ok === false) {
      const detail = typeof data?.detail === "string" ? data.detail : data?.message;
      throw Object.assign(Error(detail || "Máy trạm chưa xác nhận yêu cầu."), { status });
    }
    if (options.image) {
      if (typeof data !== "string" || !data.startsWith("/9j/")) throw Error("Không có ảnh JPEG.");
      return "data:image/jpeg;base64," + data;
    }
    if (login) {
      if (!data?.token || !data.user?.role) throw Error("Cần cập nhật máy trạm.");
      session = data.token;
      return data.user;
    }
    if (path === "/mobile/logout" || path === "/mobile/password") clear();
    return data;
  }
  return { request, clear, image: path => request(path, { image: true }) };
}
