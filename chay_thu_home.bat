:; exec /bin/sh "$(dirname "$0")/scripts/macos.sh" "${0##*/}" "$@" # macOS
@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo TẮT nguồn servo và nguồn động cơ. Giữ cáp USB và jack nguồn tròn. Đỡ tay khi tắt.
echo Đóng test_server nếu đang mở. GIỮ nguồn servo TẮT cho tới khi được nhắc bật.
pause
python firmware\bringup_test.py COM6 --home
pause
