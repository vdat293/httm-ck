"""Prepare the Vite distribution before opening the camera or serial port."""
import os
import shutil
import subprocess
from pathlib import Path


WEB = Path(__file__).resolve().parents[1] / "web"
DIST = WEB / "dist"
PAGES = ("index", "console", "teach", "train-tay", "detach", "detach-train")


def ensure_web_build():
    lock = WEB / "package-lock.json"
    inputs = [lock, WEB / "package.json", WEB / "index.html", WEB / "vite.config.js"]
    inputs.extend(p for p in (WEB / "src").rglob("*") if p.is_file())
    outputs = [DIST / f"{page}.html" for page in (*PAGES, "access")]
    if all(p.is_file() for p in outputs) and (DIST / "assets").is_dir():
        if min(p.stat().st_mtime_ns for p in outputs) >= max(p.stat().st_mtime_ns for p in inputs):
            return

    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if not npm:
        raise RuntimeError("Cần Node.js và npm để build giao diện trong thư mục web.")
    installed = WEB / "node_modules" / ".package-lock.json"
    if not installed.exists() or installed.stat().st_mtime_ns < lock.stat().st_mtime_ns:
        subprocess.run([npm, "ci", "--include=dev", "--no-audit", "--no-fund"], cwd=WEB, check=True)
    subprocess.run([npm, "run", "build"], cwd=WEB, check=True)
