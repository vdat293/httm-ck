# Mobile App

Ứng dụng di động giám sát hệ thống và xử lý ngoại lệ (đề xuất: **Flutter** hoặc **React Native / Expo**), kết nối cùng Backend FastAPI qua REST API và WebSocket.

## Chức năng chính
- Xem thống kê sản lượng theo khu vực (`BAC`, `TRUNG`, `NAM`, `ERROR`) theo thời gian thực.
- Nhận cảnh báo khi có bưu kiện rơi vào `ZONE_ERROR` (`DAMAGED` / `UNREADABLE`).
- Xem ảnh chụp bưu kiện lỗi, cho phép nhân viên quét lại mã bằng camera điện thoại hoặc phân loại thủ công.
- Tra cứu lịch sử theo mã vận đơn.
