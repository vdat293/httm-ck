# Dashboard trình diễn

Mở [index.html](index.html) trong trình duyệt. Giữ [style.css](style.css) cùng thư mục để trang hiển thị đúng khi mở trực tiếp.

- Phần tổng quan ghi số bưu kiện đã xử lý và số lượng theo từng khu vực.
- Phần giám sát minh họa vị trí khung camera và trạng thái thiết bị.
- Bảng cuối trang ghi thời gian, mã kiện, khu vực, cách nhận diện và kết quả của từng dòng mẫu.

Các số liệu và trạng thái được khai báo trong HTML. Khi đổi số kiện theo khu vực, sửa tổng số kiện cho khớp. CSS quy định bố cục và cho bảng cuộn ngang trên màn hình hẹp.

Màn hình vận hành lấy trạng thái từ thiết bị khi chạy [chay_test_server.bat](../../chay_test_server.bat) và mở `http://localhost:8099/`.
