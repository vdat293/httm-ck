// Run via npm run apk, after the Capacitor Android assets have been synced.
import { execSync } from "node:child_process";
import { createHash, X509Certificate } from "node:crypto";
import { copyFile, mkdir, readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";

const emulator = process.argv.includes("--emulator");
const phone = process.argv.includes("--phone");
const variant = phone ? "stationRelease" : emulator ? "stationEmulator" : "debug";
if (phone || emulator) {
  const source = "../backend/storage/mobile-private/station-ca.cer";
  const ca = new X509Certificate(await readFile(source));
  if (!ca.ca) throw new Error("Chứng chỉ trạm không phải CA.");
  const raw = `android/app/build/generated/${variant}/res/raw`;
  await mkdir(raw, { recursive: true });
  await writeFile(join(raw, "station_ca.cer"), ca.raw);
  console.log("CA trạm (SHA-256):", ca.fingerprint256);
}

const wrapper = process.platform === "win32" ? ".\\gradlew.bat" : "sh ./gradlew";
const task = phone ? "-PstationPhone :app:assembleStationRelease" : emulator ? "-PstationEmulator :app:assembleStationEmulator" : ":app:assembleDebug";
execSync(wrapper + " " + task + " --console=plain", { cwd: "android", stdio: "inherit" });

const folder = "../output";
const name = phone ? "TramPhanLoai-release.apk" : emulator ? "TramPhanLoai-emulator-debug.apk" : "TramPhanLoai-debug.apk";
const apk = join(folder, name);
await mkdir(folder, { recursive: true });
if (phone) {
  const { signRelease } = await import("./sign-release.mjs");
  await signRelease(process.argv.includes("--init-key"));
}
const builtName = phone ? "station-signed.apk" : `app-${variant}.apk`;
await copyFile(`android/app/build/outputs/apk/${variant}/${builtName}`, apk);
const hash = createHash("sha256").update(await readFile(apk)).digest("hex");
await writeFile(apk + ".sha256", hash + "  " + name + "\n");
console.log(phone ? "APK Release:" : "APK cài thử:", apk, "\nSHA-256:", hash);
