import { createRoot, hydrateRoot } from "react-dom/client";
import { pages, Station } from "./App.jsx";

const root = document.getElementById("root");
const page = pages.find(item => item.path === location.pathname);

async function start() {
  if (["/login", "/account"].includes(location.pathname)) {
    const { default: Access } = await import("./pages/Access.jsx");
    document.getElementById("boot").hidden = true;
    createRoot(root).render(<Access />);
    return;
  }
  if (!page) return location.replace("/");
  const { default: Panel } = await page.load();
  const app = <Station page={page} Panel={Panel} />;
  document.title = page.title + " · Trạm phân loại bưu kiện";
  if (root.hasChildNodes()) hydrateRoot(root, app);
  else createRoot(root).render(app);
}

start().catch(error => {
  console.error(error);
  document.getElementById("boot").textContent = "Không tải được giao diện điều khiển. Kiểm tra kết nối và tải lại trang.";
});
