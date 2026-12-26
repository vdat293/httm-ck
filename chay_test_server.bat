:; exec /bin/sh "$(dirname "$0")/scripts/macos.sh" "${0##*/}" "$@" # macOS
@echo off
setlocal
cd /d "%~dp0"
if exist backend\.venv\Scripts\python.exe (
  set "PY=backend\.venv\Scripts\python.exe"
) else (
  set "PY=python"
  if exist "%LOCALAPPDATA%\Python\bin\python3.11.exe" set "PY=%LOCALAPPDATA%\Python\bin\python3.11.exe"
)
if not defined TEST_SERVER_PORT set "TEST_SERVER_PORT=8099"
if "%~1"=="accounts" (
  "%PY%" -X utf8 -m test_server.mobile_auth
  pause
  exit /b
)
echo Web may tinh: https://127.0.0.1:%TEST_SERVER_PORT%/
if "%HTTM_MOBILE%"=="1" echo Ket noi app dien thoai: https://127.0.0.1:%TEST_SERVER_PORT%/mobile/connect
"%PY%" -X utf8 test_server\server.py
echo.
echo Server da dung. Nhan phim bat ky de dong cua so.
pause >nul
