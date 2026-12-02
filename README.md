# Hệ thống Phân loại Bưu kiện tại Trung tâm Logistics Thông minh

Đồ án cuối kỳ môn **Hệ thống thông minh**.

Hệ thống tự động phát hiện, kiểm tra ngoại quan, nhận diện **Barcode / QR Code** (có **OCR Fallback** khi mã hỏng), định vị tâm & góc xoay bằng **YOLO11n-OBB**, và điều khiển **cánh tay robot 6 DOF + băng tải (ESP32-S3)** phân loại bưu kiện vào 4 khu vực: **Bắc (`BAC`) – Trung (`TRUNG`) – Nam (`NAM`) – Lỗi (`ERROR`)**, kèm **Web Dashboard** và **Mobile App** giám sát.

## Tài liệu chính
- Kiến trúc hệ thống, sơ đồ chân phần cứng, giao thức UART, AI pipeline và Database Schema: xem [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
- Firmware mẫu tham chiếu chân dây & thiết bị: xem [firmware/reference/robot_teaching_web.ino](firmware/reference/robot_teaching_web.ino) và [firmware/README.md](firmware/README.md).

## Cấu trúc dự án
- `docs/` — Tài liệu đặc tả kiến trúc & thiết kế.
- `firmware/` — Firmware ESP32-S3 và file `.ino` mẫu tham chiếu.
- `backend/` — Server Python FastAPI, AI Pipeline (YOLO-OBB + zxing-cpp + PaddleOCR), UART ESP32 và SQLite/PostgreSQL.
- `ai_training/` — Dataset, cấu hình và trọng số huấn luyện `YOLO11n-OBB`.
- `web/` — Giao diện Web Dashboard.
- `mobile/` — Ứng dụng di động giám sát & xử lý hàng lỗi.
