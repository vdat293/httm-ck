import { readFile, writeFile } from "node:fs/promises";
import { renderToString } from "react-dom/server";
import { pages, Station } from "./App.jsx";

// FastAPI serves these documents directly. Device access starts only in the browser.
const template = await readFile("dist/index.html", "utf8");
await writeFile("dist/access.html", template);
const manifest = JSON.parse(await readFile("dist/.vite/manifest.json", "utf8"));
for (const page of pages) {
  const { default: Panel } = await page.load();
  const content = renderToString(<Station page={page} Panel={Panel} />);
  const entry = manifest["src/pages/" + Panel.name + ".jsx"];
  const links = [
    '<link rel="modulepreload" href="/' + entry.file + '">',
    ...entry.css.map(file => '<link rel="stylesheet" href="/' + file + '">'),
  ];
  const html = template.replace("<title>", "<title>" + page.title + " · ")
    .replace("</head>", links.join("\n    ") + "\n  </head>")
    .replace('<div id="root"></div>', () => '<div id="root" inert>' + content + "</div>");
  const name = page.path.slice(1) || "index";
  await writeFile("dist/" + name + ".html", html);
}
