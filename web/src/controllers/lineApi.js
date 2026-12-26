export async function api(path, method = "GET", body = undefined, advisor = false) {
  const opts = { method, cache: "no-store", signal: AbortSignal.timeout(path.startsWith("line/advisor?") ? 16000 : 4500) };
  if (body !== undefined) {
    opts.headers = { "Content-Type": "application/json" };
    opts.body = JSON.stringify(body);
  }
  if (advisor) opts.headers = { ...opts.headers, "X-HTTM-Advisor": "1" };
  const r = await fetch("/api/" + path, opts);
  const data = await r.json();
  if (!r.ok || data.ok === false) throw Error(data.detail || data.message || "Thiết bị chưa xác nhận lệnh.");
  return data;
}
