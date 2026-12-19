"""Theo dõi trực tiếp chân GPIO0 (nút BOOT) khi ESP32-S3 kẹt ở chế độ chờ nạp.

Chỉ đọc thanh ghi và reset ESP32, không ghi flash, không điều khiển servo hay băng tải.
Chạy:  python firmware/gpio0_monitor.py COM6
"""
import contextlib
import io
import sys
import time

import serial
from esptool.cmds import detect_chip

GPIO_IN = 0x6000403C  # bit 0 là mức của GPIO0


def boot_mode(port):
    """Reset ESP32 rồi trả về dòng khởi động."""
    link = serial.Serial()
    link.port, link.baudrate, link.timeout = port, 115200, 0.1
    link.dtr = link.rts = False
    link.open()
    try:
        link.rts = True
        time.sleep(0.2)
        link.rts = False
        text, end = "", time.monotonic() + 2
        while time.monotonic() < end:
            text += link.read(4096).decode("utf8", "replace")
        return text
    finally:
        link.close()


def watch(port):
    """In mức GPIO0 mỗi khi đổi. Trả về khi chân lên mức cao liên tục 2 giây."""
    with contextlib.redirect_stdout(io.StringIO()):
        chip = detect_chip(port, 115200, "no-reset")
    try:
        last, high_since = None, None
        while True:
            level = chip.read_reg(GPIO_IN) & 1
            if level != last:
                print(time.strftime("%H:%M:%S"), "GPIO0 đã NHẢ, giữ nguyên..." if level else "GPIO0 đang bị KÉO XUỐNG GND", flush=True)
                last, high_since = level, time.monotonic()
            if level and time.monotonic() - high_since >= 2:
                return
            time.sleep(0.1)
    finally:
        chip._port.close()


def main():
    sys.stdout.reconfigure(encoding="utf8")
    port = sys.argv[1] if len(sys.argv) > 1 else "COM6"
    waiting = False
    while True:
        try:
            boot = boot_mode(port)
            if "SPI_FAST_FLASH_BOOT" in boot:
                print("\nĐÃ HẾT KẸT. ESP32 khởi động bình thường. Đóng cửa sổ này và chạy chay_thu_home.bat.")
                return 0
            if "DOWNLOAD" in boot:
                watch(port)
            else:
                print("Chưa đọc được ESP32, đang thử lại.", flush=True)
            waiting = False
        except KeyboardInterrupt:
            return 1
        except Exception as error:  # rút cáp USB giữa chừng là bình thường ở bài này
            if not waiting:
                print(f"Đang chờ cắm cáp USB ({type(error).__name__}).", flush=True)
                waiting = True
            time.sleep(1)


if __name__ == "__main__":
    sys.exit(main())
