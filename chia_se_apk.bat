:; exec /bin/sh "$(dirname "$0")/scripts/macos.sh" "${0##*/}" "$@" # macOS
@echo off
setlocal
cd /d "%~dp0"
set "PY=python"
if exist "%LOCALAPPDATA%\Python\bin\python3.11.exe" set "PY=%LOCALAPPDATA%\Python\bin\python3.11.exe"
if exist backend\.venv\Scripts\python.exe set "PY=backend\.venv\Scripts\python.exe"
"%PY%" -X utf8 -m test_server.apk_share --open
if errorlevel 1 pause
