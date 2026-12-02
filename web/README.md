# Web Dashboard

Giao diện Web giám sát và điều khiển hệ thống phân loại bưu kiện (đề xuất: **React + Vite** hoặc **Next.js**).

## Chức năng chính
- **Live Camera Monitor:** Xem luồng MJPEG trực tiếp kèm khung OBB, góc xoay và mã khu vực.
- **Robot & Conveyor Control:** Điều khiển băng tải (`BELT:START/STOP`, tốc độ PID) và cánh tay robot (`HOME`, tinh chỉnh từng servo).
- **Analytics Dashboard:** Biểu đồ sản lượng theo khu vực (`BAC`, `TRUNG`, `NAM`, `ERROR`) và phương thức nhận diện (`QR`, `BARCODE`, `OCR`, `DAMAGED`).
- **Parcel History:** Tra cứu lịch sử bưu kiện kèm ảnh snapshot và xử lý hàng lỗi.
