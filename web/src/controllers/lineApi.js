export async function api(path, method = "GET", body = undefined) {
  const opts = { method, cache: "no-store", signal: AbortSignal.timeout(4500) };
  if (body !== undefined) {
    opts.headers = { "Content-Type": "application/json" };
    opts.body = JSON.stringify(body);
  }
  const r = await fetch("/api/" + path, opts);
  const data = await r.json();
  if (!r.ok || data.ok === false) throw Error(data.detail || data.message || "Thiết bị chưa xác nhận lệnh.");
  return data;
}
