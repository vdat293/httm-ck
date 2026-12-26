#!/bin/sh
# cmd.exe skips the first line of each .bat as a label. On macOS, sh runs it.
set -eu
CDPATH='' cd "$(dirname "$0")/.."
launcher=$1
shift

if [ -x backend/.venv/bin/python ]; then
    py=backend/.venv/bin/python
elif command -v python3 >/dev/null; then
    py=python3
else
    echo "Cần cài Python 3. Xem hướng dẫn macOS trong README.md." >&2
    exit 1
fi

prepare_camera() {
    # The bundled executable targets arm64 and macOS 26 or later.
    [ "$(uname -s)" = Darwin ] || return 0
    version=$(sw_vers -productVersion)
    if [ "$(uname -m)" = arm64 ] && [ "${version%%.*}" -ge 26 ] && [ -f test_server/cam_capture ]; then
        [ -x test_server/cam_capture ] || chmod u+x test_server/cam_capture
        return
    fi

    helper="$PWD/test_server/build/cam_capture"
    if [ ! -x "$helper" ] || [ test_server/cam_capture.swift -nt "$helper" ] || [ test_server/cam_capture.plist -nt "$helper" ]; then
        mkdir -p test_server/build
        if ! xcrun swiftc test_server/cam_capture.swift -o "$helper" \
            -Xlinker -sectcreate -Xlinker __TEXT -Xlinker __info_plist -Xlinker test_server/cam_capture.plist; then
            echo "Không biên dịch được chương trình camera. Kiểm tra Xcode Command Line Tools." >&2
            return 0
        fi
    fi
    export HTTM_CAM_HELPER="$helper"
}

case "$launcher" in
    quan_ly_mobile.bat)
        exec "$py" -X utf8 -m test_server.mobile_auth ;;
    chia_se_apk.bat)
        exec "$py" -X utf8 -m test_server.apk_share --open ;;
    chay_web.bat|chay_test_server.bat|chay_mobile.bat)
        if [ "$launcher" = chay_web.bat ]; then export HTTM_MOBILE=0; fi
        if [ "$launcher" = chay_mobile.bat ]; then
            export HTTM_MOBILE=1
        elif [ "${1:-}" = accounts ]; then
            exec "$py" -X utf8 -m test_server.mobile_auth
        fi
        export TEST_SERVER_PORT="${TEST_SERVER_PORT:-8099}"
        prepare_camera
        echo "Web máy tính https://127.0.0.1:$TEST_SERVER_PORT/"
        exec "$py" -X utf8 test_server/server.py ;;
esac

confirm() {
    printf 'Nhấn Enter để tiếp tục hoặc Ctrl+C để dừng. '
    IFS= read -r answer && [ -z "$answer" ] || exit 1
}

port=${1:-${HTTM_ESP32_PORT:-${SERIAL_PORT:-}}}
if [ -z "$port" ]; then
    for device in /dev/cu.usb* /dev/cu.wchusb* /dev/cu.SLAB_USBtoUART*; do
        [ -c "$device" ] || continue
        if [ -n "$port" ]; then
            echo "Có nhiều cổng USB. Xem ls /dev/cu.* rồi chạy sh $launcher /dev/cu.TEN_CONG" >&2
            exit 1
        fi
        port=$device
    done
fi
case "$port" in
    /dev/cu.*|/dev/tty.*) echo "Cổng ESP32 đã chọn: $port" ;;
    *) echo "Không tìm thấy cổng ESP32 hợp lệ. Xem ls /dev/cu.* rồi chạy sh $launcher /dev/cu.TEN_CONG" >&2
       exit 1 ;;
esac

upload() {
    echo "Bước này nạp bản firmware mới, mất khoảng 1-2 phút."
    confirm
    if ! arduino-cli compile --upload -p "$port" \
        --fqbn esp32:esp32:esp32s3:CDCOnBoot=default,FlashSize=4M,PSRAM=disabled \
        firmware/smart_logistics_esp32; then
        echo "NẠP LỖI. Kiểm tra Arduino CLI, đóng test_server hoặc Serial Monitor rồi chạy lại." >&2
        exit 1
    fi
}

case "$launcher" in
    chay_thu_phan_cung.bat)
        exec "$py" -X utf8 firmware/bringup_test.py "$port" ;;
    chay_xem_gpio0.bat)
        echo "TẮT nguồn servo và nguồn động cơ, chỉ cắm cáp USB. Đóng test_server nếu đang mở."
        echo "Màn hình sẽ báo ngay khi chân GPIO0 hết bị kéo xuống GND. Không có gì chuyển động."
        confirm
        exec "$py" -X utf8 firmware/gpio0_monitor.py "$port" ;;
    chay_thu_lai.bat)
        echo "TẮT nguồn servo và nguồn động cơ, chỉ để cáp USB. Đỡ tay khi tắt."
        upload
        echo "Đã nạp xong. GIỮ nguồn servo TẮT. Lấy hết vật trên băng rồi BẬT nguồn động cơ."
        mode=--belt ;;
    chay_nap_thu_cam_bien.bat|chay_thu_cam_bien.bat|chay_thu_home.bat)
        echo "TẮT nguồn servo và nguồn động cơ. Giữ cáp USB và jack nguồn tròn. Đỡ tay khi tắt."
        mode=--sensors
        case "$launcher" in
            chay_nap_thu_cam_bien.bat)
                upload
                echo "Đã nạp xong. GIỮ nguồn servo và nguồn động cơ TẮT. Phần tiếp theo chỉ thử cảm biến." ;;
            chay_thu_cam_bien.bat)
                echo "Bài này chỉ thử hai cảm biến, không nạp firmware, không có gì chuyển động."
                open output/huong_dan/cam_bien_A_B.jpg || echo "Không mở được ảnh hướng dẫn." >&2 ;;
            chay_thu_home.bat)
                echo "Đóng test_server nếu đang mở. GIỮ nguồn servo TẮT cho tới khi được nhắc bật."
                mode=--home ;;
        esac ;;
    *) echo "Không nhận ra lệnh $launcher" >&2; exit 1 ;;
esac
confirm
exec "$py" -X utf8 firmware/bringup_test.py "$port" "$mode"
