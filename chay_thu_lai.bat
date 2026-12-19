:; exec /bin/sh "$(dirname "$0")/scripts/macos.sh" "${0##*/}" "$@" # macOS
@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo TẮT nguồn servo và nguồn động cơ, chỉ để cáp USB. Đỡ tay khi tắt.
echo Bước này nạp bản firmware mới, mất khoảng 1-2 phút.
pause
"C:\Program Files\Arduino CLI\arduino-cli.exe" compile --upload -p COM6 --fqbn "esp32:esp32:esp32s3:CDCOnBoot=default,FlashSize=4M,PSRAM=disabled" firmware\smart_logistics_esp32
if errorlevel 1 (
  echo NẠP LỖI. Đóng test_server hoặc Serial Monitor rồi chạy lại.
  pause
  exit /b 1
)
echo.
echo Đã nạp xong. GIỮ nguồn servo TẮT. Lấy hết vật trên băng rồi BẬT nguồn động cơ.
pause
python firmware\bringup_test.py COM6 --belt
pause
