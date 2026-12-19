// Produce native resources from the same parcel mark as the installed web app.
import { readdir } from "node:fs/promises";
import sharp from "sharp";

const icon = "public/icon-512.png";
const res = "android/app/src/main/res/";
const ios = "ios/App/App/Assets.xcassets/";
const background = "#183242";
async function tile(path, width, height, size) {
  const input = await sharp(icon).resize(size, size).flatten({ background }).png().toBuffer();
  await sharp({ create: { width, height, channels: 3, background } })
    .composite([{ input, gravity: "centre" }]).removeAlpha().png().toFile(path);
}
for (const folder of await readdir(res)) {
  const scale = { mdpi:1, hdpi:1.5, xhdpi:2, xxhdpi:3, xxxhdpi:4 }[folder.split("-").pop()];
  const dir = res + folder + "/";
  if (folder.startsWith("mipmap-") && scale) {
    for (const name of ["ic_launcher", "ic_launcher_round"]) {
      await tile(dir + name + ".png", 48 * scale, 48 * scale, 48 * scale);
    }
    await tile(dir + "ic_launcher_foreground.png", 108 * scale, 108 * scale, 78 * scale);
  }
  if ((await readdir(dir)).includes("splash.png")) {
    const path = dir + "splash.png";
    const { width, height } = await sharp(path).metadata();
    await tile(path, width, height, Math.floor(Math.min(width, height) * 0.34));
  }
}
await tile(ios + "AppIcon.appiconset/AppIcon-512@2x.png", 1024, 1024, 1024);
for (const filename of await readdir(ios + "Splash.imageset")) {
  if (filename.endsWith(".png")) await tile(ios + "Splash.imageset/" + filename, 2732, 2732, 420);
}
