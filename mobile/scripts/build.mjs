import { build } from "esbuild";
import { copyFile, mkdir, readFile, writeFile } from "node:fs/promises";

const read = path => readFile(path, "utf8");
await mkdir("dist", { recursive: true });
const html = (await read("public/index.html"))
  .replace("initial-scale=1", "initial-scale=1, viewport-fit=cover")
  .replace('<link rel="manifest" href="manifest.webmanifest">', '')
  .replace('<script type="module" src="monitor.js"></script>', '<script defer src="app.js"></script>')
  .replace('<main class="wrap">', '<main class="wrap">' + await read("src/connect.html"))
  .replace('<section id="login"', '<div id="session" hidden><section id="login"')
  .replace('</main>', '</div></main>')
  .replace('<div id="report"', (await read("src/control.html")) + '<div id="report"')
  .replace('<h2>Đổi mật khẩu cá nhân</h2>', '<button id="alerts">Bật thông báo</button><p id="alertState" class="muted"></p><h2>Đổi mật khẩu cá nhân</h2>')
  .replace('<a href="/" id="operate" hidden>Mở web vận hành trên máy tính →</a>', '<button id="operate" hidden>Vận hành tay gắp →</button>')
  .replace("Mở trang Vận hành trên máy tính để bắt đầu quét.", "Trạm đang chờ bật chế độ đọc mã.");
await writeFile("dist/index.html", html);
await writeFile("dist/monitor.css", await read("public/monitor.css") + "\n" + await read("src/app.css"));
for (const name of ["icon-192.png", "icon-512.png"]) await copyFile("public/" + name, "dist/" + name);
await build({ entryPoints: ["src/main.js"], outfile: "dist/app.js", bundle: true,
  platform: "browser", target: ["safari15", "chrome95"], format: "iife", legalComments: "inline" });
console.log("Đã đóng gói giao diện trong mobile/dist.");
