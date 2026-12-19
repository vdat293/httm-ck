:; exec /bin/sh "$(dirname "$0")/scripts/macos.sh" "${0##*/}" "$@" # macOS
@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo TẮT nguồn servo và nguồn động cơ, chỉ cắm cáp USB. Đóng test_server nếu đang mở.
echo Màn hình sẽ báo ngay khi chân GPIO0 hết bị kéo xuống GND. Không có gì chuyển động.
pause
python firmware\gpio0_monitor.py COM6
pause
