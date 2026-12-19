:; exec /bin/sh "$(dirname "$0")/scripts/macos.sh" "${0##*/}" "$@" # macOS
@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo TẮT nguồn servo và nguồn động cơ. Giữ cáp USB và jack nguồn tròn.
echo Bài này chỉ thử hai cảm biến, không nạp firmware, không có gì chuyển động.
start "" "output\huong_dan\cam_bien_A_B.jpg"
pause
python firmware\bringup_test.py COM6 --sensors
pause
