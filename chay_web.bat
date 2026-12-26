:; exec /bin/sh "$(dirname "$0")/scripts/macos.sh" "${0##*/}" "$@" # macOS
@echo off
setlocal
set "HTTM_MOBILE=0"
call "%~dp0chay_test_server.bat" %*
