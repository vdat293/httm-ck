import { useLayoutEffect, useState } from "react";
import "./station.css";

// Each device panel has its own document so switching pages also closes its streams.
export const pages = [
  { path: "/", title: "Vận hành", load: () => import("./pages/Line.jsx") },
  { path: "/console", title: "Thiết lập", load: () => import("./pages/Console.jsx") },
  { path: "/teach", title: "Dạy điểm gắp", load: () => import("./pages/Teach.jsx") },
  { path: "/train-tay", title: "Hiệu chỉnh tay", load: () => import("./pages/TrainArm.jsx") },
  { path: "/detach", title: "Gán mã", load: () => import("./pages/Detach.jsx") },
  { path: "/detach-train", title: "Thu thập ảnh", load: () => import("./pages/Capture.jsx") },
];

export function Station({ page, Panel }) {
  const [account, setAccount] = useState(null);
  useLayoutEffect(() => {
    document.getElementById("root").inert = false;
    document.getElementById("boot").hidden = true;
    let closed = false, timer;
    async function verify() {
      try {
        const response = await fetch("/web/me", { cache: "no-store", signal: AbortSignal.timeout(5000) });
        if (response.status === 401) return location.replace("/login?next=" + page.path);
        if (!response.ok) throw Error();
        const next = await response.json();
        if (closed) return;
        if (next.role !== "admin" && (page.path !== "/" || next.role !== "manager")) {
          return location.replace(next.role === "manager" ? "/" : "/account");
        }
        setAccount(next);
      } catch {
        if (!closed) setAccount(null);
      }
      if (!closed) timer = setTimeout(verify, 10000);
    }
    verify();
    return () => { closed = true; clearTimeout(timer); };
  }, [page.path]);
  return (
    <>
      <div className="station">
        <div className="station-inner">
          <strong>Trạm phân loại bưu kiện</strong>
          <nav aria-label="Điều hướng chính">
            {pages.filter(item => account?.role === "admin" || item.path === page.path).map(({ path, title }) => (
              <a key={path} href={path} aria-current={page.path === path ? "page" : undefined}>{title}</a>
            ))}
          </nav>
          <a className="profile" href="/account" title="Giám sát và quản lý tài khoản">
            {account?.local ? "Máy chủ · Toàn quyền" :
              account ? account.name + " · " + (account.role === "admin" ? "Chủ quản" : "Quản lý") : "Tài khoản"}
          </a>
        </div>
      </div>
      <Panel admin={account?.role === "admin"} />
    </>
  );
}
