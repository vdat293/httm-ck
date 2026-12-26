# Hệ thống Phân loại Bưu kiện tại Trung tâm Logistics Thông minh

Đồ án cuối kỳ môn **Hệ thống thông minh**.

Hệ thống tự động phát hiện, kiểm tra ngoại quan, nhận diện **Barcode / QR Code** (có **OCR Fallback** khi mã hỏng), định vị tâm & góc xoay bằng **YOLO11n-OBB**, và điều khiển **cánh tay robot 6 DOF + băng tải (ESP32-S3)** phân loại bưu kiện vào 4 khu vực: **Bắc (`BAC`) – Trung (`TRUNG`) – Nam (`NAM`) – Lỗi (`ERROR`)**, kèm **Web Dashboard** và **Mobile App** giám sát.

## Tài liệu chính
- Kiến trúc hệ thống, sơ đồ chân phần cứng, giao thức UART, AI pipeline và Database Schema: xem [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
- Firmware mẫu tham chiếu chân dây & thiết bị: xem [firmware/reference/robot_teaching_web.ino](firmware/reference/robot_teaching_web.ino) và [firmware/README.md](firmware/README.md).

## Chạy các file `.bat` trên Windows và macOS

Trên **Windows**, mở một trong hai tệp dưới đây. Trên **macOS**, mở Terminal tại thư mục gốc và thêm `sh` trước tên tệp.

| Nhu cầu | Tệp khởi chạy | Mở trên máy tính |
| --- | --- | --- |
| Web trên máy tính | [chay_web.bat](chay_web.bat) | [Trang web vận hành](https://127.0.0.1:8099/) |
| App điện thoại, có thể dùng cùng web | [chay_mobile.bat](chay_mobile.bat) | [Mã QR để kết nối app](https://127.0.0.1:8099/mobile/connect) |

Trên máy chủ, mở [dashboard](https://127.0.0.1:8099/) bằng `127.0.0.1` hoặc `localhost` để vào thẳng với toàn quyền. Khóa màn hình khi rời máy. App, trang `/mobile/` và web qua địa chỉ IP mạng nội bộ vẫn yêu cầu đăng nhập. Khi dùng ADB reverse, đường hầm hoặc proxy cục bộ, đặt `HTTM_REQUIRE_LOGIN=1` trước khi khởi chạy để yêu cầu đăng nhập cả trên máy chủ.

Hai giao diện dùng chung một máy chủ điều khiển. Nếu đang chạy chế độ điện thoại, mở thêm trang web vận hành mà không khởi động máy chủ thứ hai. Nếu đang chạy riêng web, dừng trạm khi an toàn rồi chuyển sang chế độ điện thoại để mở kết nối Wi-Fi.

### Chuẩn bị trên macOS

Cài Python 3.11 và Node.js kèm npm. Tạo môi trường Python trên Mac một lần bằng các lệnh sau.

```sh
python3 -m venv backend/.venv
backend/.venv/bin/python -m pip install -r backend/requirements.txt esptool
```

Các lệnh ưu tiên `backend/.venv/bin/python`, sau đó tìm `python3` trong `PATH`. Nếu chỉ thử phần cứng, có thể thay dòng cài thư viện bằng `backend/.venv/bin/python -m pip install pyserial esptool`. Hai lệnh nạp firmware cần thêm `arduino-cli` trong `PATH`, gói board ESP32 3.x và **Adafruit PWM Servo Driver Library**.

| Việc cần làm | Lệnh trên macOS |
| --- | --- |
| Mở trạm trên máy tính | `sh chay_web.bat` |
| Mở trạm cho điện thoại qua Wi-Fi | `sh chay_mobile.bat` |
| Quản lý tài khoản | `sh quan_ly_mobile.bat` hoặc `sh chay_test_server.bat accounts` |
| Chia sẻ [APK Release đã ký](mobile/README.md) và mở trang QR | `sh chia_se_apk.bat` |
| Thử toàn bộ phần cứng | `sh chay_thu_phan_cung.bat` |
| Thử hai cảm biến | `sh chay_thu_cam_bien.bat` |
| Nạp firmware rồi thử cảm biến | `sh chay_nap_thu_cam_bien.bat` |
| Đưa từng khớp về HOME | `sh chay_thu_home.bat` |
| Nạp firmware rồi thử băng tải | `sh chay_thu_lai.bat` |
| Theo dõi GPIO0 | `sh chay_xem_gpio0.bat` |

Chỉ chạy một máy chủ trạm tại một thời điểm. Dừng bằng **Ctrl+C**. Để đổi cổng HTTPS, dùng ví dụ `TEST_SERVER_PORT=9000 sh chay_mobile.bat`. Với Gradle, vào thư mục `mobile/android` rồi chạy `sh gradlew.bat --version`.

Chương trình camera đi kèm dành cho Apple Silicon chạy macOS 26 trở lên. Trên Mac Intel hoặc macOS cũ hơn, lệnh mở trạm sẽ thử biên dịch lại từ mã Swift vào `test_server/build/`. Cài Xcode Command Line Tools bằng `xcode-select --install` nếu thiếu. Cho phép Terminal truy cập camera khi macOS hỏi.

### Chọn cổng ESP32 trên macOS

Đóng máy chủ và Serial Monitor trước khi thử phần cứng. Các lệnh thử tự chọn nếu chỉ tìm thấy một cổng USB phù hợp. Kiểm tra tên cổng trước khi xác nhận nạp hoặc chạy thử. Nếu có nhiều cổng, dùng `ls /dev/cu.*` rồi truyền tên cổng thật, ví dụ `sh chay_thu_cam_bien.bat /dev/cu.usbserial-0001`. Có thể đặt `export HTTM_ESP32_PORT=/dev/cu.usbserial-0001` cho cả máy chủ và các lần thử trong cùng Terminal. Cổng truyền trực tiếp được ưu tiên.

## Cấu trúc dự án
- `docs/` — Tài liệu đặc tả kiến trúc & thiết kế.
- `firmware/` — Firmware ESP32-S3 và file `.ino` mẫu tham chiếu.
- `backend/` — Server Python FastAPI, AI Pipeline (YOLO-OBB + zxing-cpp + PaddleOCR), UART ESP32 và SQLite/PostgreSQL.
- `ai_training/` — Dataset, cấu hình và trọng số huấn luyện `YOLO11n-OBB`.
- [web/](web/README.md) — Giao diện React + Vite. Chạy [chay_web.bat](chay_web.bat) để mở trạm qua FastAPI.
- [mobile/](mobile/README.md) — Source Capacitor cho Android, iOS và giao diện trình duyệt để giám sát, xử lý hàng lỗi và vận hành theo phân quyền. Chạy [chay_mobile.bat](chay_mobile.bat), làm theo hướng dẫn chứng chỉ rồi mở [mã QR kết nối](https://127.0.0.1:8099/mobile/connect) trên máy tính.
