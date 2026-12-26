# Web Dashboard

Giao diện giám sát và điều khiển hệ thống phân loại bưu kiện dùng **React + Vite**. FastAPI trong `test_server` phục vụ giao diện, REST API, luồng camera MJPEG và WebSocket UART trên cùng một cổng.

## Chạy trên máy tính

Chuẩn bị môi trường Python của trạm, Node.js và npm. Bản này đã được thử với Node.js 26.13.1 và npm 11.20.0.

1. Chạy [chay_web.bat](../chay_web.bat) từ thư mục dự án. Khi cần build, [web_build.py](../test_server/web_build.py) tự chạy `npm ci` nếu thiếu thư viện hoặc tệp khóa đã thay đổi, rồi chạy `npm run build`. Lần cài đầu cần kết nối đến npm.
2. Khi FastAPI khởi động xong, làm theo [hướng dẫn chứng chỉ](../mobile/README.md) rồi [mở trang web](https://127.0.0.1:8099/). Dashboard tại `127.0.0.1` hoặc `localhost` trên đúng cổng HTTPS của trạm mở thẳng với toàn quyền. Chọn **Máy chủ · Toàn quyền** để xem lịch sử và quản lý tài khoản. Nếu có đặt `TEST_SERVER_PORT`, dùng cổng đã chọn. Khóa màn hình khi rời máy.
3. Để giám sát từ điện thoại, dùng [chế độ di động](../mobile/README.md). Chỉ chạy một tiến trình điều khiển thiết bị tại một thời điểm.

Web qua IP mạng, app, Vite và máy chủ ASGI bên ngoài vẫn yêu cầu đăng nhập theo quyền. Khi dùng proxy, đường hầm hoặc ADB reverse, đặt `HTTM_REQUIRE_LOGIN=1` trước khi chạy trạm vì kết nối chuyển tiếp có thể đến từ địa chỉ cục bộ.

## Đồng bộ Hộp IR

Trên Camera 1, tài khoản chủ quản có thể chọn [Hộp IR và cách xử lý QR](../test_server/DEEPSEEK.md) hoặc cấu hình gắp đã dạy trước đây. Ứng dụng điện thoại dùng chế độ nâng đọc lại khi chọn Hộp IR. Tài khoản quản lý giữ quyền chạy cấu hình cũ và dừng hệ thống. Cả web và điện thoại dùng chung API của trạm, nhật ký quét và lịch sử gắp. Không chạy đồng thời một tiến trình khác giữ cổng ESP32.

## Các trang

| Đường dẫn | Chức năng | Mã nguồn |
| --- | --- | --- |
| `/login` | Đăng nhập web | [Access.jsx](src/pages/Access.jsx) |
| `/account` | Giám sát, lịch sử, quản lý tài khoản và đăng xuất | [Access.jsx](src/pages/Access.jsx) |
| `/` | Vận hành, xem camera và nhật ký, đánh giá lần gắp | [Line.jsx](src/pages/Line.jsx) |
| `/console` | Thiết lập camera, băng chuyền, servo và UART | [Console.jsx](src/pages/Console.jsx) |
| `/teach` | Dạy điểm gắp và lưu mẫu | [Teach.jsx](src/pages/Teach.jsx) |
| `/train-tay` | Hiệu chỉnh tay, xem lịch sử gắp và xuất báo cáo | [TrainArm.jsx](src/pages/TrainArm.jsx) |
| `/detach` | Gán mã cho từng kiện, xem khung và góc OBB | [Detach.jsx](src/pages/Detach.jsx) |
| `/detach-train` | Chụp và lọc ảnh huấn luyện | [Capture.jsx](src/pages/Capture.jsx) |

## Phát triển giao diện

Trong thư mục `web`, chạy các lệnh sau để chuẩn bị và kiểm tra giao diện.

```powershell
npm.cmd ci
npm.cmd run lint
npm.cmd run build
```

Khi chỉnh sửa, giữ FastAPI đang chạy và mở một cửa sổ khác trong `web` để chạy `npm.cmd run dev`. Mở địa chỉ Vite in ra. Vite dùng chứng chỉ HTTPS do trạm tạo tự động, chuyển tiếp `/web`, `/api` và `/ws` tới FastAPI trên máy tính. Đăng nhập tại `/login` trên cổng Vite. Khi dùng chứng chỉ riêng, chạy build và mở trực tiếp FastAPI. Nếu FastAPI gắn với thiết bị thật, các nút ở bản phát triển cũng gửi lệnh thật. Tải lại trang sau khi sửa mã vì dự án đã tắt HMR để tránh tạo nhiều kết nối thiết bị.

[App.jsx](src/App.jsx) dùng chung thanh điều hướng. Mỗi trang tải riêng mã JavaScript và CSS của mình. Khi chuyển trang, trình duyệt đóng tài liệu cũ và các luồng đang mở. Các module trong [controllers](src/controllers/) giữ logic giao tiếp thiết bị, xử lý ảnh và cập nhật canvas. Vite tạo HTML cho từng trang trước khi FastAPI phục vụ. Chỉnh sửa trong `src`, thư mục `dist` sẽ được tạo lại khi build.

## Yêu cầu chức năng của đồ án

Hai mục đầu hiện có trong các trang Vận hành, Gán mã và Thiết lập. Hai mục cuối vẫn cần tích hợp dữ liệu từ backend nghiệp vụ và bổ sung giao diện.

- **Live Camera Monitor:** Xem luồng MJPEG trực tiếp kèm khung OBB, góc xoay và mã khu vực.
- **Robot & Conveyor Control:** Điều khiển băng tải (`BELT:START/STOP`, tốc độ PID) và cánh tay robot (`HOME`, tinh chỉnh từng servo).
- **Analytics Dashboard:** Biểu đồ sản lượng theo khu vực (`BAC`, `TRUNG`, `NAM`, `ERROR`) và phương thức nhận diện (`QR`, `BARCODE`, `OCR`, `DAMAGED`).
- **Parcel History:** Tra cứu lịch sử bưu kiện kèm ảnh snapshot và xử lý hàng lỗi.
