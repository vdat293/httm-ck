import { useEffect, useState } from "react";
import { pages } from "../App.jsx";
import "./Access.css";

const roles = { admin: "Chủ quản", manager: "Quản lý", viewer: "Nhân viên", disabled: "Đã khóa" };
const zones = { BAC: "Bắc", TRUNG: "Trung", NAM: "Nam", ERROR: "Hàng lỗi" };
const login = location.pathname === "/login";

async function request(path, body) {
  const response = await fetch("/web/" + path, {
    cache: "no-store", signal: AbortSignal.timeout(10000),
    ...(body && { method: "POST", headers: { "Content-Type": "application/json", "X-Station": "web" },
      body: JSON.stringify(body) }),
  }).catch(() => { throw Error("Không kết nối được với trạm. Hãy thử lại."); });
  if (response.status === 401 && path !== "login") {
    if (!login) location.replace("/login?next=/account");
    return null;
  }
  const data = await response.json();
  if (!response.ok) throw Error(typeof data.detail === "string" ? data.detail : "Kiểm tra lại thông tin đã nhập.");
  return data;
}

function enter(user) {
  const next = new URLSearchParams(location.search).get("next");
  if (user.role === "viewer" || next === "/account") return location.replace("/account");
  location.replace(user.role === "admin" && pages.some(p => p.path === next) ? next : "/");
}

function Form({ action, title, done, children }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function submit(event) {
    event.preventDefault();
    const form = event.currentTarget;
    setBusy(true);
    setError("");
    try {
      const result = await request(action, Object.fromEntries(new FormData(form)));
      if (result) {
        form.reset();
        await done(result);
      }
    } catch (e) { setError(e.message); }
    finally { setBusy(false); }
  }
  return <form onSubmit={submit}>
    {children}
    {error && <p className="err" role="alert">{error}</p>}
    <button className="primary" disabled={busy}>{busy ? "Đang xử lý…" : title}</button>
  </form>;
}

function Directory() {
  const [users, setUsers] = useState([]);
  const [message, setMessage] = useState("");
  async function refresh() { setUsers(await request("accounts") || []); }
  useEffect(() => { refresh().catch(e => setMessage(e.message)); }, []);
  return <details>
    <summary>Quản lý tài khoản</summary>
    {users.map(u => <p key={u.name}>{u.name} · {roles[u.role]}</p>)}
    <Form action="accounts" title="Lưu tài khoản" done={async () => {
      await refresh();
      setMessage("Đã cập nhật tài khoản.");
    }}>
      <label>Tên đăng nhập<input name="name" required minLength="3" maxLength="40" autoComplete="off" /></label>
      <label>Quyền truy cập<select name="role" defaultValue="" required>
        <option value="" disabled>Chọn quyền</option>
        {Object.entries(roles).map(([key, name]) => <option key={key} value={key}>{name}</option>)}
      </select></label>
      <label>Mật khẩu mới<input type="password" name="password" minLength="12" maxLength="128" autoComplete="new-password" /></label>
      <small>Nhập 12–128 ký tự, trừ khi khóa tài khoản. Lưu thay đổi sẽ đăng xuất tài khoản này trên mọi thiết bị.</small>
    </Form>
    <p role="status">{message}</p>
  </details>;
}

function Monitor({ user }) {
  const [status, setStatus] = useState(null);
  const [history, setHistory] = useState(null);
  const [query, setQuery] = useState("");
  const [error, setError] = useState("");
  const [before, setBefore] = useState([]);
  useEffect(() => {
    let closed = false, timer;
    async function update() {
      try {
        const params = new URLSearchParams({ search: query });
        if (before.length) params.set("before", before.at(-1));
        const [state, list] = await Promise.all([request("status"), request("history?" + params)]);
        if (closed || !state || !list) return;
        if (state.user.role !== user.role || state.user.name !== user.name) return location.reload();
        setStatus(state);
        setHistory(list);
        setError("");
      } catch (e) {
        if (!closed) { setStatus(null); setHistory(null); setError(e.message); }
      }
      if (!closed) timer = setTimeout(update, 5000);
    }
    update();
    return () => { closed = true; clearTimeout(timer); };
  }, [query, before, user]);
  return <section>
    <div className="bar"><h1>Giám sát trạm</h1>
      {status && <span className={status.online ? "ok" : "warn"}>{status.online ? "ESP32 đã kết nối" : "ESP32 mất kết nối"}</span>}
    </div>
    {error && <p role="alert" className="err">{error}</p>}
    {status && <div className="counts">{Object.entries(zones).map(([key, name]) =>
      <div key={key} className={"zone-" + key}>{name}<b>{status.counts[key] ?? 0}</b></div>)}</div>}
    <div className="bar"><h2>Lịch sử phân loại</h2>
      <form onSubmit={event => {
        event.preventDefault();
        setQuery(event.currentTarget.elements.search.value.trim());
        setBefore([]);
      }}>
        <input type="search" name="search" placeholder="Mã vận đơn" aria-label="Mã vận đơn" maxLength="64" />
        <button>Tìm</button>
      </form>
    </div>
    {history && <><div className="scroll"><table>
      <thead><tr><th>Thời gian</th><th>Mã vận đơn</th><th>Phân loại</th></tr></thead>
      <tbody>{history.items.map(row => <tr key={row.id}>
        <td>{new Date(row.at.replace(" ", "T")).toLocaleString("vi-VN")}</td>
        <td>{row.code || "Chưa đọc được"}</td><td>{zones[row.zone] || "Chưa xác định"}</td>
      </tr>)}</tbody>
    </table></div>
    {!history.items.length && <p>Chưa có kiện hàng phù hợp.</p>}
    <div className="bar">
      <button disabled={!before.length} onClick={() => setBefore(before.slice(0, -1))}>Trang trước</button>
      <button disabled={!history.next} onClick={() => setBefore([...before, history.next])}>Trang sau</button>
    </div></>}
  </section>;
}

export default function Access() {
  const [user, setUser] = useState(null);
  const [error, setError] = useState("");
  useEffect(() => {
    document.title = (login ? "Đăng nhập" : "Tài khoản") + " · Trạm phân loại bưu kiện";
    request("me").then(data => {
      if (data) login ? enter(data) : setUser(data);
    }).catch(e => setError(e.message));
    function restore(event) { if (event.persisted) location.reload(); }
    window.addEventListener("pageshow", restore);
    return () => window.removeEventListener("pageshow", restore);
  }, []);
  return <div className="access">
    <div className="station"><div className="station-inner"><strong>Trạm phân loại bưu kiện</strong>
      {user && user.role !== "viewer" && <a href="/">Vận hành tay gắp →</a>}
    </div></div>
    {error && <p className="err" role="alert">{error} <a href={location.pathname}>Tải lại</a></p>}
    {login && <main className="signin"><section>
      <h1>Đăng nhập trạm</h1>
      <p className="muted">Dùng tài khoản được cấp tại máy trạm.</p>
      <Form action="login" title="Đăng nhập" done={enter}>
        <label>Tên đăng nhập<input name="name" required maxLength="40" autoComplete="username" autoFocus /></label>
        <label>Mật khẩu<input name="password" type="password" required maxLength="128" autoComplete="current-password" /></label>
      </Form>
    </section></main>}
    {user && <main className="account">
      <aside>
        <h2>{user.name}</h2><p>{roles[user.role]}</p>
        {user.local ? <p className="muted">Máy này có toàn quyền vận hành. Khóa màn hình khi rời trạm.</p> : <>
          <Form action="logout" title="Đăng xuất" done={() => location.replace("/login")} />
          <details><summary>Đổi mật khẩu</summary>
            <Form action="password" title="Đổi và đăng nhập lại" done={() => location.replace("/login")}>
              <label>Mật khẩu hiện tại<input name="current" type="password" required autoComplete="current-password" /></label>
              <label>Mật khẩu mới (12–128 ký tự)<input name="password" type="password" required minLength="12" maxLength="128" autoComplete="new-password" /></label>
            </Form>
          </details>
        </>}
        {user.role === "admin" && <Directory />}
      </aside>
      <Monitor user={user} />
    </main>}
  </div>;
}
