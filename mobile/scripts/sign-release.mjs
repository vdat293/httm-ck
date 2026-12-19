import { execFileSync } from "node:child_process";
import { randomBytes } from "node:crypto";
import { access, mkdir, readdir, writeFile } from "node:fs/promises";
import { join } from "node:path";

const directory = "android/.signing";
const store = join(directory, "station.p12");
const protectedPassword = join(directory, "password.dpapi");

function windows(command, env = process.env) {
  return execFileSync("powershell.exe", ["-NoProfile", "-NonInteractive", "-Command",
    "$ErrorActionPreference='Stop'; " + command], { encoding: "utf8", env }).trim();
}

export async function signRelease(initKey) {
  if (process.platform !== "win32") throw Error("Khóa ký này được bảo vệ bằng Windows DPAPI.");
  const java = join(process.env.JAVA_HOME, "bin");
  const tools = join(process.env.ANDROID_HOME, "build-tools");
  const [version] = (await readdir(tools)).filter(v => /^\d+\.\d+\.\d+$/.test(v))
    .sort((a, b) => b.localeCompare(a, "en", { numeric: true }));
  const signer = join(tools, version, "lib/apksigner.jar");
  const folder = "android/app/build/outputs/apk/stationRelease";
  const unsigned = join(folder, "app-stationRelease-unsigned.apk");
  const signed = join(folder, "station-signed.apk");
  await access(signer);
  await access(unsigned);
  if (initKey) {
    // Never replace a previous signing identity, including an incomplete one.
    await mkdir(directory);
    const sid = windows("[Security.Principal.WindowsIdentity]::GetCurrent().User.Value");
    execFileSync("icacls.exe", [directory, "/inheritance:r", "/grant:r", "*" + sid + ":(OI)(CI)F"]);
    const encrypted = windows("ConvertFrom-SecureString (ConvertTo-SecureString $env:HTTM_APK_PASSWORD -AsPlainText -Force)",
      { ...process.env, HTTM_APK_PASSWORD: randomBytes(32).toString("hex") });
    await writeFile(protectedPassword, encrypted, { flag: "wx" });
  }
  await access(protectedPassword);
  const password = windows("$p = Get-Content android/.signing/password.dpapi | ConvertTo-SecureString; " +
    "[Net.NetworkCredential]::new('', $p).Password");
  if (!/^[0-9a-f]{64}$/.test(password)) throw Error("Không mở được mật khẩu khóa ký.");
  const options = { stdio: "inherit", env: { ...process.env, HTTM_APK_PASSWORD: password } };
  if (initKey) {
    execFileSync(join(java, "keytool.exe"), ["-genkeypair", "-noprompt", "-storetype", "PKCS12",
      "-keystore", store, "-alias", "station", "-storepass:env", "HTTM_APK_PASSWORD",
      "-keyalg", "RSA", "-keysize", "3072", "-validity", "12000", "-dname", "CN=Tram Phan Loai, O=HTTM, C=VN"], options);
  }
  execFileSync(join(java, "java.exe"), ["-jar", signer, "sign", "--ks", store, "--ks-key-alias", "station",
    "--ks-pass", "env:HTTM_APK_PASSWORD", "--v4-signing-enabled", "false", "--out", signed, unsigned], options);
  execFileSync(join(java, "java.exe"), ["-jar", signer, "verify", "--print-certs", signed], { stdio: "inherit" });
}
