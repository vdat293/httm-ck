:; exec /bin/sh "$(dirname "$0")/scripts/macos.sh" "${0##*/}" "$@" # macOS
@echo off
chcp 65001 >nul
cd /d "%~dp0"
python firmware\bringup_test.py COM6
pause
