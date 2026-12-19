import assert from "node:assert/strict";
import { readFile, readdir } from "node:fs/promises";
import sharp from "sharp";

const read = name => readFile(name, "utf8");
const json = async name => JSON.parse(await read(name));
const config = await json("capacitor.config.json");
const android = "android/app/src/main/";
const ios = "ios/App/App/";
const files = ["app.js", "icon-192.png", "icon-512.png", "index.html", "monitor.css"];
const html = await read("dist/index.html");
const ids = [...html.matchAll(/ id="([^"]+)"/g)].map(match => match[1]);
assert.equal(new Set(ids).size, ids.length, "Trùng id giao diện");
for (const file of ["public/monitor.js","src/main.js","src/control.js","src/qr.js"]) {
  const code = await read(file);
  for (const [, id] of code.matchAll(/(?:\$|getElementById)\("([\w-]+)"\)/g)) {
    assert.ok(ids.includes(id), file + " thiếu phần tử " + id);
  }
}
assert.ok(html.includes('src="app.js"') && !html.includes("monitor.js"));
assert.equal(config.server.url, undefined);
for (const folder of [android + "assets/", ios]) {
  const copied = (await readdir(folder + "public")).filter(name => !["cordova.js","cordova_plugins.js"].includes(name));
  assert.deepEqual(copied.sort(), files);
  const platform = await json(folder + "capacitor.config.json");
  assert.equal(platform.appId, config.appId);
  assert.equal(platform.appName, config.appName);
  for (const name of files) {
    const source = await readFile("dist/" + name);
    const copy = await readFile(folder + "public/" + name);
    assert.ok(source.equals(copy), "Chạy lại npm run sync để cập nhật " + name);
  }
}
const plist = await read(ios + "Info.plist");
const manifest = await read(android + "AndroidManifest.xml");
for (const key of ["NSCameraUsageDescription","NSLocalNetworkUsageDescription","NSPhotoLibraryUsageDescription"]) {
  assert.ok(plist.includes("<key>" + key + "</key>"));
}
for (const permission of ["INTERNET","CAMERA","POST_NOTIFICATIONS"]) {
  assert.ok(manifest.includes("android.permission." + permission));
}
assert.ok((await read("ios/App/App.xcodeproj/project.pbxproj")).includes("PRODUCT_BUNDLE_IDENTIFIER = " + config.appId + ";"));
assert.ok((await read("android/app/build.gradle")).includes('applicationId "' + config.appId + '"'));
const androidPlugins = await json(android + "assets/capacitor.plugins.json");
const iosPlugins = (await json(ios + "capacitor.config.json")).packageClassList;
for (const name of ["AppPlugin","LocalNotificationsPlugin","BrowserPlugin"]) {
  assert.ok(androidPlugins.some(plugin => plugin.classpath.endsWith("." + name)));
  assert.ok(iosPlugins.some(plugin => plugin.endsWith(name)));
}
const icon = await sharp(ios + "Assets.xcassets/AppIcon.appiconset/AppIcon-512@2x.png").metadata();
assert.deepEqual([icon.width,icon.height,icon.hasAlpha],[1024,1024,false]);
console.log("Android và iOS đã đồng bộ giao diện, quyền, plugin và mã ứng dụng " + config.appId);
